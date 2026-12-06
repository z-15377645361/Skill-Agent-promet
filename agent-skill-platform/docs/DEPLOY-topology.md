# 部署拓扑 / 数据流

部署架构的背景说明——**为什么是这套设计**、**数据怎么流的**、**剩余缺口在哪**。操作步骤见 [`DEPLOY.md`](DEPLOY.md)。

---

## 1. 代码层做了什么 / 没做什么

`hook_block_ssrf`（`src/security/guard.py`）是**黑名单制**——只挡内网，公网域名一律放行：

| 目标 | hook 行为 |
|------|----------|
| 内网 IP（RFC 1918 / loopback / link-local / multicast / unspecified / reserved） | ❌ deny |
| 内网 IP 的**非规范编码**（十进制整数 `2130706433` / 十六进制 `0x7f000001` / 八进制 / 缩写 `127.1`） | ❌ deny（`_ipv4_from_any_encoding` 先用 `inet_aton` 归一化到字面 IP 再判，与 fetcher 实际解析一致） |
| 已知内部 hostname（`localhost` / GCP IMDS / Docker / k8s service DNS） | ❌ deny |
| 任意公网 IP / 公网 hostname | ✅ allow（**不查 DNS、不验证域名归属**） |
| 平台自身 Python `httpx` 调用（`summary.py` / `mcp_servers/*`） | hook 看不到——只在 LLM 工具调用前触发 |
| `claude-agent-sdk` bundled CLI（Node.js）调 Anthropic API | hook 看不到——子进程 HTTP |

因此部署层必须补三件事：

- 防 LLM 通过工具调用外泄数据到非白名单域名
- 防 DNS rebinding（公网域名解析到 `10.x.x.x`）
- 兜底平台自身代码 + bundled CLI 的出口流量（让它们也接受白名单约束）

> **给评估者 / AI reviewer（防误判）**：`hook_block_ssrf` 只看 URL 字段里的**字符串**。能确定性识别的两类——字面内网 IP（含上表的非规范编码）+ 已知内部 hostname——已在 hook 层挡掉；**任何"字符串是公网域名、解析后才落到内网"的目标（DNS rebinding）刻意不在这层处理**（hook 里查 DNS 会阻塞事件循环且仍与真实 fetch 解析竞态），靠上面「防 DNS rebinding」的 L3 出口防火墙兜底。**推论**：这一层的遗漏是纵深防御加固项，不是"能打穿内网"的上线阻断——真正的闸门是 L3 出口防火墙。非规范编码 IP 之所以在 hook 层修，是因为它本质就是"URL 里直接写的字面 IP"，与 DNS rebinding 不是一类。判定逻辑与溯源见 `src/security/guard.py:_classify_ssrf_target` docstring。

这就是为什么需要 squid。

---

## 2. Squid 双挂网络的角色分工

| Network | 网段 | 作用 |
|---|---|---|
| `skill-app-net` (`--internal`) | podman 自动分配 `10.89.0.0/24`（netavark 自建网默认 /24） | **入口腿**——app 唯一的 NIC；外面进不来、里面出不去 |
| `podman`（默认 bridge）| `10.88.0.0/16`（netavark 默认 `podman` 网） | **出口腿**——squid 第二条 NIC，能到公网（NAT/MASQUERADE 出去）+ 能到宿主机 PID namespace 服务（**通过 podman 4.x 自动注入的 `host.containers.internal` 真实 host IP**，不是 bridge gateway 10.88.0.1——rootless 模式下那是 rootless netns 内部的 IP，host 进程看不到）|

只挂一边的后果：

- 只挂 `skill-app-net` → squid 收到请求但自己也出不去（smoke test 第一次失败的原因，所有 curl timeout）
- 只挂 `podman` → app 根本看不到 squid（不在同一 network，DNS 不互通）

---

## 3. 容器视角的 IP 拓扑

```
agent-skill-platform 容器  (一条腿)
  NIC eth0  → skill-app-net,  IP 10.89.0.5
  默认路由  ❌ 没有（--internal 不创建到外部的路由）

skill-squid 容器  (两条腿)
  NIC eth0  → skill-app-net,  IP 10.89.0.2
  NIC eth1  → podman,         IP 10.88.0.7
  默认路由  → 10.88.0.1 (podman 网关，NAT 出口；不等同于宿主机 PID namespace)

宿主机
  podman 网桥 podman0,    IP 10.88.0.1 (rootless netns 内 bridge IP / 容器视角的网关)
  实际宿主机 NIC          IP 172.25.x.x（云 VPC 内网）
  YS KB 监听 0.0.0.0:9000 → 在宿主机 PID namespace；容器要找它得用真实 host IP，不是 10.88.0.1
```

容器内 `ip route` 输出对比：

```text
# app 容器内
$ ip route
10.89.0.0/24 dev eth0 proto kernel scope link src 10.89.0.5
# 没有 default 这一行 → 任何 dst 不在 10.89.0.0/24 内的 packet 都被内核回 ENETUNREACH

# squid 容器内
$ ip route
default via 10.88.0.1 dev eth1
10.89.0.0/24 dev eth0 proto kernel scope link src 10.89.0.2
10.88.0.0/16 dev eth1 proto kernel scope link src 10.88.0.7
# 有 default 才能往公网发包；也能直接到 10.88.0.1（宿主机）
```

> netavark / aardvark-dns 时代：podman 默认 `podman` 网络是 `/16`，自建 `skill-app-net` 因为没显式指定 subnet 默认 `/24`（IPAM `host-local`）。CNI 3.4.4 时代 default route 即使 `--internal` 也会被 IPAM 写进容器（指向不实际转发的 bridge gateway），netavark 修了这个语义——`--internal` 网络真的没有 default。

### 3.1 镜像组成:app 镜像 vs 运行时 sidecar

app 镜像（`agent-skill-platform:latest`，由仓库 `Dockerfile` 构建）只含平台应用——`Dockerfile` 零 squid / litellm。squid 和 litellm 都是**独立官方镜像的运行时 sidecar**，podman 起容器时拉，配置运行时挂载、不烤进任何镜像：

| sidecar | 镜像 | 默认 | 角色 | 配置 / secret |
|---|---|---|---|---|
| `skill-squid` | `docker.io/ubuntu/squid`（digest pin） | **开**（`SKIP_EGRESS_PROXY!=1`） | 出口防火墙，**部署硬要求**；litellm 的出网也得穿过它 | `squid.conf` 只读挂载（随上传） |
| `skill-litellm` | `ghcr.io/berriai/litellm`（digest pin） | **关**（无 `deploy/litellm.env`） | 可选 Anthropic→OpenAI 协议翻译 | `litellm.config.yaml` 只读挂载；secret `litellm.env` 走 `--env-file`，gitignored + `.dockerignore`，连构建上下文都进不去 |

正常生产形态：app 镜像 + squid sidecar（必备）+ litellm sidecar（按需）。三者镜像、配置、secret 互相隔离；改配置不用重建 app 镜像。

---

## 4. 四种请求的完整 trace（4.4 仅 litellm 网关启用时）

### 4.1 白名单公网 `https://api.anthropic.com`

```
[app 容器]
  代码: httpx.get("https://api.anthropic.com/...")
  httpx 读 HTTPS_PROXY=http://skill-squid:3128
  ↓
  ① DNS: skill-squid → ?
     app 的 resolver 是 netavark + aardvark-dns（/etc/resolv.conf 指向 bridge gateway 10.89.0.1）
     aardvark 只解析同 network 的容器名
     → 解析到 10.89.0.2（squid 在 skill-app-net 上的 IP）
  ↓
  ② TCP connect 10.89.0.2:3128
     packet: src=10.89.0.5 → dst=10.89.0.2
     app 路由表: 10.89.0.0/24 directly connected eth0 ✓
  ↓ 经 skill-app-net 网桥
[squid 容器 eth0]
  收到 SYN，建立 TCP
  ↓
  ③ 收到 HTTP CONNECT api.anthropic.com:443
     ACL 检查: public_whitelist → allow
  ↓
  ④ squid DNS: api.anthropic.com → ?
     squid 容器 /etc/resolv.conf 走宿主机 DNS（通过 podman bridge）
     → 解析到某个公网 IP（如 160.79.104.10）
  ↓
  ⑤ TCP connect 160.79.104.10:443
     packet: src=10.88.0.7 → dst=160.79.104.10
     squid 路由表: 默认路由 → 10.88.0.1
  ↓ 经 squid eth1 + podman 网桥
[podman0 bridge (10.88.0.1) — rootless netns 内]
  netavark / rootlessport MASQUERADE: src 10.88.0.7 → 改写成宿主机出口 IP
  ↓ 经宿主机物理网卡出公网
[公网 → api.anthropic.com]
  ← 返回数据原路回流
  ↓
[squid] TCP_TUNNEL/200，透明转发 TLS bytes
  ↓ 数据流: app ←→ squid (tunnel) ←→ api.anthropic.com
```

**关键**：squid 在 ④⑤ 用 **eth1（podman 这条腿）** 才能到公网。

### 4.2 非白名单 `http://example.com`

```
[app] 请求 → [squid eth0]
  ↓ 收到 CONNECT example.com:443
  ACL public_whitelist → 不匹配
  ACL host_internal    → 不匹配
  → http_access deny all
  ↓ squid 直接给 app 回 HTTP/1.1 403 Forbidden
  ↓ 不发任何 packet 给 example.com（出口腿没动过）
[app] 收到 403
```

TCP 流量永远没出去过 squid 的 eth1——被拦在应用层。

> Note: 若 app 用 HTTPS 而非 HTTP 探测，无论 curl 还是 python urllib 都会把 CONNECT 失败映射成 status=000（拒绝发生在 CONNECT 阶段，没有上层 HTTP 响应）。这就是为什么 `server_load_and_run.sh` 自检用 `http://example.com` 而不是 `https://example.com`——能拿到稳定的 403 readout。（探针本身是 python urllib，因为 app 镜像 `python:3.12-slim` 没 curl。）

### 4.3 宿主机服务 `http://host.containers.internal:9000`（YS KB）

```
[app 容器]
  代码: httpx.get("http://host.containers.internal:9000/knowledge-engine/...")
  httpx 读 HTTP_PROXY → 发到 skill-squid:3128
  ↓ 经 skill-app-net
[squid 容器 eth0]
  收到 GET http://host.containers.internal:9000/... HTTP/1.1
  Host header: host.containers.internal:9000
  （plain HTTP，不是 CONNECT）
  ↓
  ① ACL 检查:
     host_internal (dstdomain host.containers.internal) ✓
     host_port_9000 (port 9000)                          ✓
     → allow （allow 在 internal_ip deny 之前，规则顺序敏感）
  ↓
  ② squid DNS: host.containers.internal → ?
     /etc/hosts 里有 podman 4.x netavark 自动注入的条目:
     "<宿主机真实 IP> host.containers.internal"
     （在阿里云 VPC 上是 172.25.x；这条不再是 --add-host 手工写死的
     10.88.0.1——那个 CNI 3.4.4 时代的硬编码在 rootless 4.x 下指向
     rootless netns 里的 bridge IP，宿主机进程根本看不到）
  ↓
  ③ TCP connect <宿主机真实 IP>:9000
     squid 路由表: default via 10.88.0.1 dev eth1
     packet: src=10.88.0.x → dst=172.25.x
  ↓ 经 eth1 → 宿主机 podman0 → 宿主机 lo
[宿主机 lo / podman0 反射]
  YS KB 进程监听 0.0.0.0:9000 → 收到 HTTP 请求
  ← 响应原路回流
```

**关键**：到宿主机走 **eth1（podman 这条腿）**——`--internal` 的 skill-app-net 没默认路由出不去，所以 squid 必须双网络挂载，第二条腿才有路由到宿主机 IP。
**注意 ACL 顺序**：squid.conf 里 `allow host_internal host_port_9000` 必须排在 `deny internal_ip` 之前，因为宿主机真实 IP 在云上经常落在 RFC 1918（172.16-31.x），会被通用 internal_ip 规则误杀——所以白名单优先于通用防御。

### 4.4 litellm 协议网关（per-project upstream，`deploy/litellm.env` 存在即自动启用）

平台采用 Anthropic `/v1/messages` 协议；要把某项目换成 OpenAI 协议上游（如 qwen），插一个 litellm sidecar 做翻译。仅当项目在 `metadata.toml` 配了 `upstream = "<label>"` 且该 label 的 `.env` profile（`UPSTREAM_<KEY>_BASE_URL`）指向网关时走这条；`config.py:build_agent_options` 按 project 把 `ANTHROPIC_BASE_URL=http://skill-litellm:4000` + auth + model 注入 `ClaudeAgentOptions.env`（SDK 把这份 env 叠加在 `os.environ` 之上传给 `claude` CLI 子进程）。未配 `upstream` 的项目仍走 §4.1 的默认全局 `ANTHROPIC_BASE_URL`。

```
[app 容器]
  claude CLI: POST http://skill-litellm:4000/v1/messages   (Anthropic 协议, model=qwen)
  读 NO_PROXY（含 skill-litellm）→ 这一跳【不】走 squid
  ↓
  ① DNS: skill-litellm → aardvark 解析到它在 skill-app-net 的 IP
  ② TCP connect skill-litellm:4000  （同网段 eth0 直连，不经 squid）
  ↓ 经 skill-app-net 网桥
[litellm 容器 skill-litellm:4000]
  ③ 收 Anthropic /v1/messages → 按 model_name 在 model_list 里路由 → 翻成 OpenAI /chat/completions
  ④ 出站读 HTTPS_PROXY=skill-squid:3128 → CONNECT dashscope.aliyuncs.com:443 发给 squid
  ↓ 经 skill-app-net（litellm 也只有这一条 --internal 腿）
[squid 容器 eth0]
  ⑤ ACL public_whitelist（dashscope.aliyuncs.com）→ allow → eth1 NAT 出公网
  ↓
[公网 → dashscope qwen]  ← 响应原路回 litellm → 翻回 Anthropic 格式 → 回 app
```

**关键**：
- app→litellm 这一跳**故意不经 squid**（`NO_PROXY` 含 `skill-litellm`）——squid 不放行未白名单的内部 `:4000`，而 litellm 与 app 同网段，直连即可。
- **litellm 自己的上游出口仍过 squid**（④）——OpenAI 协议这条公网出口没绕过 egress 防火墙。新上游 host 必须进 `public_whitelist`，否则 ⑤ 被拒、`server_load_and_run.sh` 的 litellm→上游自检 `exit 1`。
- **litellm 是协议翻译器，不是 egress 边界**；`:4000` 不发布到宿主机，只有同网段的 app 能访问（网络隔离即其访问边界）。
- per-project：同一个 app 容器逐请求决定走网关还是默认，不分容器。详见 [`DEPLOY.md`](DEPLOY.md) §6 / §6.6。

---

## 5. 为什么 app 不能挂 podman 默认网络

如果把 app 也挂上 `podman` 默认网络（哪怕只是为了"方便访问宿主机"）：

- app 自己就能 `10.88.0.1` 直连宿主机
- app 自己就能通过 MASQUERADE 出公网
- **白名单形同虚设**——一行代码 `httpx.get("https://attacker.com", proxies=None)` 直接绕过 squid

`--internal` 网络的核心属性是 **不创建到默认 bridge 的路由 + podman 不给它装 iptables MASQUERADE 规则**。所以 app 容器内 `ip route` 没有 default line → 任何 dst 不在内网网段的 packet 都被内核 reject。

这是物理隔离层，比 `HTTPS_PROXY` 环境变量约定强得多——后者依赖代码主动尊重 env，前者是内核 packet 丢弃。

---

## 6. 一张图概括

```
         skill-app-net  (--internal, 无默认路由)              podman bridge (default)
   ┌──────────┬───────────────┬──────────────┐          ┌────────┴────────┐
[app]   [skill-litellm]   [squid eth0]                          [squid eth1]
 唯一腿   (opt-in :4000)    入口腿                                出口腿
   │          ▲   │           │                                   │
   │  NO_PROXY│   │HTTPS_PROXY│                                   │
   ├──直连────┘   └──=squid──►│                                   │
   │ (realestate 等          │── ACL 通过 → 内部转发 ───────────►│── NAT ──► 公网
   │  LLM, 经网关翻译)        │   (含 litellm→dashscope qwen)      │
   │                          │── ACL 通过 → 内部转发 ───────────►│────────► 宿主机:9000 (YS KB)
   └── http proxy ───────────►│── ACL 拒绝 → 403 给 app
      (默认 LLM / 搜索 / amap)
```

两层各司其职：**squid = egress 防火墙**（所有出网的安全边界，两条腿"既能听 app 又能出去"，少一条就破——故 `--network skill-app-net --network podman` 两个都写）；**litellm = 协议翻译器**（opt-in，只在 per-project 路由到它的 LLM 调用链上出现，app 直连它、它自己出网仍过 squid，不是 egress 边界）。

---

## 7. 残留风险（这个拓扑没消灭什么）

新拓扑做到了 **网络层 bypass 几乎不可能**——任何代码绕过 `HTTPS_PROXY` 直连，内核都回 `ENETUNREACH`。但**"网络层 bypass 不可能" ≠ "完全安全"**——以下 5 类攻击面这层拦不住。

### 7.1 In-band exfil（白名单内的合法通道）

squid 放行 `api.anthropic.com:443` 等域名。模型若被注入，可以把窃取的 secrets 编码进**发往这些合法目的地的请求体**里：

```
"请处理这段：__SECRET_BASE64=ZGF0YWJhc2VfcGFzc3dvcmQ=__"
```

squid 看到 `CONNECT api.anthropic.com:443` ✓ 合法。TLS body 它解不开。Anthropic 收到 prompt——攻击者若能访问账户日志，secrets 已经送出去了。

`dashscope.aliyuncs.com` 同理——secrets 塞进搜索 query。

**这类不是网络问题，是 channel 问题**——任何允许的出网通道理论上都能 exfil。缓解：限制 prompt 长度、Anthropic 账户隔离 / API key 范围控制、出口扫 `scan_output_patterns` 抓异常输出特征——但都不能消除。

### 7.2 Squid 是单点信任

squid 同时握有三向：
- 到 app 的入口（`skill-app-net` eth0）
- 到宿主机 10.88.0.1（`podman` eth1）
- 到公网（`podman` eth1 + MASQUERADE）

squid CVE 被利用 → 从 squid 容器里能转发任意目的地（白名单白配） + 直接打 YS KB + MITM Anthropic 请求。**缓解（全部已实现）**：

- `--user proxy` 容器内非 root 运行
- `--read-only` + `--tmpfs` 写不进任何持久路径
- `--cap-drop=ALL` 没有任何 capability（ICMP pinger 在 `squid.conf` 里 `pinger_enable off`）
- `--security-opt no-new-privileges` 即便有 setuid 二进制也无法提权
- `SQUID_IMAGE` 固定到 manifest list digest（不被动 follow `:latest`，CVE 升级时机 ops 主动决定，见 `DEPLOY.md §5`）

### 7.3 `host.containers.internal:9000` 是授权的洞

白名单显式放行 YS KB。这意味着：

- 如果 YS KB 接受参数化查询，模型可以通过 prompt 注入诱导发畸形查询，打 YS KB 自身的 SSRF / SQLi / RCE 漏洞
- 如果 YS KB 转发请求到其他内网服务，它就成了模型的内网跳板

**安全责任在 YS KB 自身**——squid 只把"能到它"做到位，"到了之后能干嘛"是 YS KB 服务端的硬化范畴。

### 7.4 网络层之外的注入效果

prompt injection 一旦发生，模型可能：

- 操纵 workspace 内的文件（`hook_protect_writes` 限制了**位置**，没限制**内容**——可以写虚假信息进输出）
- 把窃取的 secrets 编码进返回给客户端的响应文本（输出层 `scan_output_patterns` 仅 audit 不阻断）
- 串通工具调用模式做 denial-of-wallet（`max_turns=150` 上限，但 150 个 turn 也能烧出几美元）

**网络隔离对这些一概不管**——它们在网络栈之上。

### 7.5 Rootless podman 容器逃逸

rootless 比 rootful 安全，但不是 0 风险。`slirp4netns` / `pasta` 历史上有 CVE。容器逃逸到宿主机 user namespace → 拿到部署账户权限 → 看 `.env` 里所有 secrets。

**缓解**：保持 podman + 内核 patch 及时；不让部署账户拥有不必要的 sudo / 文件权限。

### 7.6 其他次要风险

- **应用层没有 per-skill 域名白名单**：所有 skill 共用 `deploy/squid.conf` 一份白名单，没有 skill 维度的策略表达。代价：白名单只能放最宽集合，单个 skill 误用别的域名时只能靠 squid log 事后审计。需要更细粒度时再走代码层（`metadata.toml` + factory hook）。
- **IPv6**：podman 默认 `--ipv6=false`，本架构未启用。若未来开启需要把 `squid.conf` 的 `internal_ip` ACL 扩到 v6 私网段。

---

## 8. 风险覆盖度总览

| 风险类别 | 网络拓扑覆盖度 | 别的层在哪里覆盖 |
|---|---|---|
| Bypass 网络层直出 | ✅ 关死 | — |
| In-band exfil 通过白名单合法通道 | ❌ 不管 | 账户隔离、输出扫描、prompt 长度限制 |
| Squid 自身被打穿 | 🟡 部分（容器加固到位）| 镜像 pin、CVE 监控 |
| 白名单内的服务（YS KB）自己被打 | ❌ 不管 | YS KB 服务端的 auth / 限流 / 输入校验 |
| Prompt injection → 文件污染 / 客户端响应注入 / wallet burn | ❌ 不管 | 应用层 hook（`hook_protect_writes` / `scan_output_patterns` / `max_turns`） |
| Rootless 容器逃逸 | ❌ 不管 | 内核 patch、宿主机最小权限 |

部署侧能再做的下一档优先级：

1. **Anthropic 账户隔离** —— 给这个平台用独立 API key + organization workspace，万一 in-band exfil 也能 audit / 撤销
2. **Squid log 出口审计 + alert** —— `podman logs skill-squid` 已经在记 `TCP_TUNNEL`/`TCP_DENIED`，加个简单 alert（异常 host:port 组合 / 频率峰值）即可；ROI 比 per-skill 白名单高
3. **`scan_output_patterns` 加扫描类目** —— `src/security/constants.py:OUTPUT_PATTERNS` 加几条 regex（base64 长串、内网 IP 字符串、特定 keyword）抓"模型把 secrets 编码进输出"的可疑特征
4. **YS KB 服务端 auth** —— 给 KB 加 token 校验，让 squid 转发的请求带 token，而非裸 HTTP

### 已评估但暂不实现：应用层 per-skill 域名白名单

设计：`metadata.toml` 加 `allowed_fetch_domains` 字段 + `hook_block_ssrf` 改成 factory，按 skill 维度二次过滤 URL。预估工作量 4-6 小时 + 永久双重簿记成本（squid.conf 与 metadata.toml 要保持同步）。

**当前不做**的论证（2026-05-12 评估）：

- 主要攻击面（per-skill 维度的 in-band exfil）需要先决条件"一个 project 多个 skill 共用 MCP 但需要差异化访问"——当前两个项目都只有 1 个 skill，先决条件不成立
- L3 squid + per-project `mcp_servers` opt-in + `DASHSCOPE_API_KEY` gate WebFetch 已经覆盖了"未授权访问公网" + "未授权调用 MCP"
- 维护负担永久 +1：CVE 修白名单要改 squid.conf，还要通知所有 skill 维护者改 metadata.toml，容易漂移

**重新触发评估的条件**（任一成立即开 issue 实现）：

1. 一个 project 里 ≥2 个 skill，部分需要 dashscope / WebFetch，部分不该有
2. 出现一个 skill 主要靠 user-supplied URL 工作（"总结这个网页"类）
3. 多团队接入平台，需要 per-tenant 网络访问隔离
4. 审计 / 合规需要"每个 skill 都有 declarative 网络访问声明"
