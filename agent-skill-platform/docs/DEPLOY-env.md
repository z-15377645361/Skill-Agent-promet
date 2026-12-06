# 服务器环境一次性设置

新机器首次部署 / 迁机器才会用到的步骤。日常 deploy / restart / 改白名单看 [`DEPLOY.md`](DEPLOY.md)。

设置完之后这份文档基本不会再翻——除非又换一台机器，或者升级 podman / OS 版本。

---

## 1. 镜像源（docker.io 不通时）

`server_load_and_run.sh` 会 `podman pull docker.io/ubuntu/squid@sha256:...`。如果服务器到 `docker.io` 不通（典型症状：`dial tcp ...:443: i/o timeout`），配一个镜像源——镜像源回源 docker.io 抓同一份内容，digest pin **不破**（digest 是内容哈希，镜像源服务的内容一致，digest 就一致）。

以**运行 podman 的用户身份**（默认 `platform`）执行：

```bash
mkdir -p ~/.config/containers
cat > ~/.config/containers/registries.conf <<'EOF'
unqualified-search-registries = ["docker.io"]

[[registry]]
prefix = "docker.io"
location = "docker.io"

[[registry.mirror]]
location = "docker.m.daocloud.io"
EOF
```

可换的镜像源（任选其一，写在 `[[registry.mirror]].location`）：

| 镜像源 | URL |
|---|---|
| DaoCloud | `docker.m.daocloud.io` |
| dockerproxy.cn | `dockerproxy.cn` |
| docker.1ms.run | `docker.1ms.run` |
| 中科院软件所 | `mirror.iscas.ac.cn` |

不信任公共镜像源（怕中间人、怕镜像源跑路），改走"本机 skopeo 拉 OCI 归档 → scp → server skopeo 灌入存储"——OCI 归档保留 manifest digest，digest pin 仍然成立；`docker save | docker load` 不保留 digest，不能走那条路。

---

## 2. podman 版本要求：≥ 4.0（必须）

**Ubuntu 22.04 默认的 podman 3.4.4 跑不起来**。这个组合上累计有 5 处不兼容（`podman rm -t` 不识别、`--tmpfs uid=` 拒绝、CNI conflist 版本错位、`--internal` 网络拒绝 dnsname plugin、`podman run` 多 `--network` 只认最后一个），更致命的是 rootless 多容器自建 CNI 网络依赖一个叫 `rootless-cni-infra` 的辅助容器，**它的镜像（`quay.io/libpod/rootless-cni-infra:3`）已经从 quay.io 退役**——导致 podman 静默退化到每容器独立 slirp4netns，inter-container 流量根本不通。这条没法 workaround，必须升级。

### 升级步骤（Ubuntu 22.04）

```bash
# 1. 加 Kubic libcontainers unstable repo
#    （"unstable" 是 OBS 命名习惯 = latest，不是字面意义的不稳定）
sudo mkdir -p /etc/apt/keyrings
curl -fsSL https://download.opensuse.org/repositories/devel:/kubic:/libcontainers:/unstable/xUbuntu_22.04/Release.key \
  | sudo gpg --dearmor -o /etc/apt/keyrings/devel_kubic_libcontainers_unstable.gpg
echo "deb [signed-by=/etc/apt/keyrings/devel_kubic_libcontainers_unstable.gpg] https://download.opensuse.org/repositories/devel:/kubic:/libcontainers:/unstable/xUbuntu_22.04/ /" \
  | sudo tee /etc/apt/sources.list.d/devel-kubic-libcontainers-unstable.list

# 2. apt update + 升级 podman / 装 netavark / aardvark-dns
sudo apt update
sudo apt install -y podman netavark aardvark-dns

# 3. 给运行容器的用户显式 pin netavark backend（这里以 ``platform`` 为例；
#    系统上多个用户都跑 podman 的话，每个都要做一次）
sudo -iu platform bash -c '
  mkdir -p ~/.config/containers
  grep -q network_backend ~/.config/containers/containers.conf 2>/dev/null \
    || printf "\n[network]\nnetwork_backend = \"netavark\"\n" >> ~/.config/containers/containers.conf
'

# 4. 清掉 CNI 时代残留（reset 清掉所有 image / container / volume，
#    所以之后要重新 podman load）
sudo -iu platform bash -c 'yes | podman system reset'

# 5. 回到正常部署链路（local_build_upload.sh + server_load_and_run.sh，见 DEPLOY.md §2）
```

升级后会拿到 podman 4.6.2 + netavark 1.3.0 + aardvark-dns 1.6.0（截至 2026-05），容器名 DNS、`--internal` 网络多容器互通、`--cap-drop=ALL` + `--user proxy` 严格 hardening 全部原生工作。

> **Ubuntu 24.04 默认就带 podman 4.9.x**——新部署的服务器优先选 24.04，跳过本节。

### 多用户共存检查

agent-skill-platform 跑在 `platform` 用户下，但同机器可能还有别的用户也用 rootless podman（这台机的实际情况：`datavibe`、`knowledge`，分别跑 datavibe-backend 和 knowledge-engine = host:9000 的 YS KB）。升级 podman 之后**他们的容器不会自动重启**——已经在跑的 conmon 守护进程继续用旧 binary，下次容器重启或他们手工跑 `podman` 命令才会用新 binary。

不需要打扰他们的运行容器，但**给每个用户的 containers.conf 也 pin netavark**，否则下次他们 deploy 时可能撞到 backend 漂移：

```bash
for u in datavibe knowledge; do
  sudo -iu "$u" bash -c '
    mkdir -p ~/.config/containers
    grep -q network_backend ~/.config/containers/containers.conf 2>/dev/null \
      || printf "\n[network]\nnetwork_backend = \"netavark\"\n" >> ~/.config/containers/containers.conf
  '
done
```

幂等、无破坏性，不动现有容器。

---

## 3. 出口防火墙（L3，部署硬要求）

`hook_block_ssrf` 只拦字面 IP / 已知 hostname，**任何解析后才落到内网的公网 hostname（DNS rebinding）必须靠 L3 出口防火墙拒绝到 RFC 1918 / loopback / link-local 的连接**。这是 [`CLAUDE.md`](../CLAUDE.md) 里点过名的"部署硬要求"——开发机 / CI 跑生产路径前先确认出口规则就位。

具体配置在云厂商安全组层做（阿里云 VPC 安全组、AWS Security Group、GCP firewall rule），不在本仓库代码层。规则示例：
- 出方向：默认 deny
- 例外：允许 443/TCP 出到公网（squid 容器自己走这条 + L7 白名单二次过滤）
- 拒绝：出到 169.254.0.0/16、其他 VPC peering 网段（按实际拓扑而定）

---

## 4. 部署用户 / 目录约定

| 项 | 值 | 说明 |
|---|---|---|
| SSH 登录账号 | `datavibe`（root-capable）| `scp` / `apt install` / `sudo` 走这个 |
| Runtime 用户 | `platform` | rootless podman 跑容器；deploy artifact 最终 chown 到这个用户 |
| 部署目录 | `/home/platform/svr/agent-skill-platform/` | tar.gz / deploy/squid.conf / results/ / logs/ 都在这里 |
| `.env` 位置 | `/home/platform/svr/agent-skill-platform/.env` | 生产 secrets，从未进入 repo；首次部署需要手工 scp 上去 |

`.env` 必须包含的字段见 [`scripts/server_load_and_run.sh`](../scripts/server_load_and_run.sh) 文件头注释。

---

## 5. 验收 checklist（迁机器后 / 全新部署后）

- [ ] `podman --version` 输出 4.0+
- [ ] `sudo -iu platform podman info | grep networkBackend` → `netavark`
- [ ] `sudo -iu platform podman pull docker.io/ubuntu/squid@sha256:...` 成功（验证镜像源）
- [ ] 本机跑 `bash scripts/local_build_upload.sh` 成功
- [ ] 服务器跑 `bash server_load_and_run.sh` 成功，self-check PASS
- [ ] 手动跑 [`DEPLOY.md §6`](DEPLOY.md) 的探针矩阵，白名单全通 + 非白名单全 403
- [ ] 宿主机服务（YS KB / 其他白名单 host:port）独立部署完毕，[`DEPLOY.md §1.1`](DEPLOY.md) 白名单清单里列的都能通

---

## 6. PPTX skill 运行时依赖（node + pptxgenjs）

`pptx-generator` skill 用 `node compile.js`（pptxgenjs，纯 JS）生成 .pptx。`node` 在 bash 白名单内（`npm` 不在——只在构建期用）。

- **生产镜像**：`Dockerfile` 多阶段从官方 `node:22-bookworm-slim` 拷 `node` 二进制 + 在 node 阶段装好的 `pptxgenjs`（最终镜像不含 npm、不碰 Debian nodejs apt 包树），并设 `ENV NODE_PATH=/usr/local/lib/node_modules`。无需额外宿主机设置。
- **本地 dev**：
  ```bash
  brew install node
  npm install -g pptxgenjs
  export NODE_PATH=$(npm root -g)   # 与启动 uvicorn 同一 shell
  uv run uvicorn src.api.main:app --port 8000 --reload
  ```
  agent 的 Bash 子进程继承 uvicorn 进程环境 → `NODE_PATH` 自动可见。
- **校验**：`NODE_PATH=$(npm root -g) node -e "require('pptxgenjs')"` 不报错。未设 NODE_PATH 时该 skill 会因 `Cannot find module 'pptxgenjs'` 失败。

