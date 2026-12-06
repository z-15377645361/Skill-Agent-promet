# datavibe-frontend 部署

## 快速部署

两条路径产出**同一种 tarball**、走**同一个 `deploy.sh`** 激活（软链原子切换）。
GitHub Actions 额度紧张/不可用时用路径 B。

### 路径 A：tag → CI 构建 → 服务器拉取（依赖 GitHub Actions）

```bash
# 1. 本地打 tag 并推送
git tag v0.1.0
git push --tags

# 2. CI 自动构建（.github/workflows/release.yml）：
#    npm ci → lint → test → build → tar → gh release create

# 3. 服务器拉取并部署（以 datavibe 用户跑，token 在其 ~/.bashrc）
/home/datavibe/svr/datavibe-frontend/deploy.sh              # latest
/home/datavibe/svr/datavibe-frontend/deploy.sh -t v0.1.0    # 指定版本（回滚也用这个）

# 预览将要变更的内容（不写入）
/home/datavibe/svr/datavibe-frontend/deploy.sh --dry-run
```

### 路径 B：本地构建 + 上传（不依赖 GitHub Actions）

```bash
# 1. 本地：门禁（typecheck/lint/test，与 CI 相同）→ build → 打包 → scp 到服务器 incoming/
#    tag 解析顺序：$TAG 环境变量 > HEAD 上的精确 git tag > 自动生成 local-日期-SHA
bash scripts/local_build_upload.sh
TAG=v0.1.0 bash scripts/local_build_upload.sh   # 显式指定 tag

# 2. 服务器：--file 模式激活（不走 GitHub API、不需要 token → 普通 bash -lc 即可）
ssh datavibe 'sudo -u datavibe -H bash -lc \
  "/home/datavibe/svr/datavibe-frontend/deploy.sh --file /home/datavibe/svr/datavibe-frontend/incoming/datavibe-frontend-<TAG>.tar.gz"'
```

- 脚本会顺手把本机 `scripts/deploy.sh` 上传覆盖服务器副本，保证服务器跑的激活逻辑和本次构建匹配。
- 打包产物统一落在 `dist/`（gitignored，下次 build 会被 vite 清掉）。sourcemap tarball
  （`*-sourcemaps.tar.gz`）**留在本地不上传**，需要长期留存就从 `dist/` 拷走归档。
- 回滚不变：`deploy.sh -t <tag>`（`releases/<tag>/` 还在就只切软链）。
- `incoming/` 里的旧 tarball 不会被自动清理，堆多了手动删。

## 发布机制：软链切换 + 版本保留

每次部署把 tarball 解压到独立的 `releases/<tag>/`，再把 `current` 软链**原子切换**到它
（`ln -sfn` 建临时链 + `mv -T` rename）。nginx 通过 `current/` 提供服务，切换在一瞬间完成，
访客永远看到全旧或全新，不会撞上半同步的目录。

- **回滚秒级**：`deploy.sh -t v0.1.0`，若 `releases/v0.1.0/` 还在本地就**跳过下载**，只切软链。
- **保留最近 7 个版本**：每次部署后按目录 mtime 清理，超出的删掉；`current` 指向的版本永不删。
  改保留数：`deploy.sh -k 10`。
- 被激活的版本会 `touch` 一下，所以回滚到老版本后它不会被当垃圾清掉。

### 首次切换（一次性）

老版本是直接 rsync 进 webroot 根目录的扁平结构。新脚本首跑会自动建好 `releases/` + `current`，
**不会动**根目录下的旧文件。确认 nginx 已指向 `current/` 且站点正常后，手动清掉残留：

```bash
cd /home/datavibe/svr/datavibe-frontend && rm -rf index.html assets favicon.svg
```

## 脚本安装（一次性）

```bash
SCRIPT=/home/datavibe/svr/datavibe-frontend/deploy.sh
mkdir -p "$(dirname "$SCRIPT")"
curl -fsSL https://raw.githubusercontent.com/YS-Insight/datavibe-frontend/main/scripts/deploy.sh \
  -o "$SCRIPT"
chmod +x "$SCRIPT"
```

脚本现在跟 `releases/`、`current` 同放在 webroot 容器内（软链方案下 retention 只动 `releases/*/`、
切换只动 `current`，不会误删它；nginx 服务 `current/` 也不会暴露它）。

私库需设置 token：
```bash
export GITHUB_DATAVIBE_FRONTEND_TOKEN=ghp_xxx
```

## 目录布局

```
/home/datavibe/svr/datavibe-frontend/   # webroot 容器
├── deploy.sh                           # 部署脚本
├── releases/
│   ├── v0.1.0/   index.html assets/ favicon.svg
│   └── v0.1.1/
└── current -> releases/v0.1.1          # nginx 指向这个软链
```

nginx 实际服务的是 `datavibe-frontend/current/`。

## nginx 配置

```nginx
# 长缓存 content-hash 资源
location ^~ /fe/assets/ {
    alias /home/datavibe/svr/datavibe-frontend/current/assets/;
    expires 1y;
    add_header Cache-Control "public, immutable";
}

# favicon（Vite 在 VITE_PUBLIC_BASE=/fe/ 下输出 /fe/favicon.svg）
location = /fe/favicon.svg {
    alias /home/datavibe/svr/datavibe-frontend/current/favicon.svg;
    expires 7d;
    add_header Cache-Control "public, max-age=604800";
}

# SPA fallback
location /fe/ {
    alias /home/datavibe/svr/datavibe-frontend/current/;
    try_files $uri $uri/ /fe/index.html;
    add_header Cache-Control "no-store, must-revalidate";
}

# 后端代理
location /be/ {
    proxy_pass http://127.0.0.1:8001/;
    proxy_http_version 1.1;
    proxy_set_header X-Forwarded-Prefix /be;
    proxy_cookie_path / /be/;
    proxy_buffering off;
    proxy_read_timeout 3600s;
}
```

nginx worker 用户（www-data）需对路径链上每一级有执行权限。`releases/` 继承了上层
`0770 other::---` 的 ACL，**默认挡住 www-data**，切到 `current/` 前必须放行：
```bash
sudo setfacl -m u:www-data:--x /home/datavibe
sudo setfacl -m u:www-data:--x /home/datavibe/svr
sudo setfacl -m u:www-data:--x /home/datavibe/svr/datavibe-frontend/releases
```
（版本子目录 `releases/<tag>/` 由 deploy 从 /tmp `mv` 进来，是 `0755`，world 可读，无需额外处理。）

nginx 默认 `disable_symlinks off`，会跟随 `current` 软链；若启用了 `open_file_cache`，
切换后旧目标可能被缓存数秒，按需调小 `open_file_cache_valid` 或保持默认关闭。

## 生产构建配置

CI 硬编码在 `.github/workflows/release.yml`：

```yaml
VITE_PUBLIC_BASE: /fe/
VITE_DATAVIBE_API_BASE_URL: /be
VITE_LOG_LEVEL: warn
```

改动需 retag 并重新发布。

## Smoke test

```bash
# SPA 加载
curl -fsS https://datavibe.aquria.cn/fe/ | grep -E '<title>|/fe/assets/'

# 未知路径 fallback
curl -fsS -o /dev/null -w "%{http_code}\n" https://datavibe.aquria.cn/fe/any/path  # 200

# 资源可访问
ASSET=$(curl -fsS https://datavibe.aquria.cn/fe/ | grep -oE '/fe/assets/[^"]+\.js' | head -1)
curl -fsS -o /dev/null -w "%{http_code}\n" "https://datavibe.aquria.cn${ASSET}"

# 后端可达
curl -fsS -o /dev/null -w "%{http_code}\n" https://datavibe.aquria.cn/be/auth/me  # 401（正常）
```