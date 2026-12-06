# 本地开发

## 前置

- Python 3.12+
- [uv](https://github.com/astral-sh/uv)
- 能 SSH `github.com`（私有 SDK 用），或者备一个 `REPO_READ_TOKEN`

## 首次安装

```bash
git clone <repo-url>
cd datavibe-backend

bash scripts/install_private.sh   # 装 colab-sso-sdk（见 private-packages.txt）
uv sync                            # 装其余依赖
cp .env.example .env               # 按下面"本地 env"调整
```

## 本地 env

`.env` 里和生产关键不同的是这几行（其余默认即可）：

```
DATAVIBE_DB=datavibe.db                       # 项目根的 SQLite 文件
AGENT_PLATFORM_URL=http://localhost:8000      # 本机 agent-skill-platform
SSO_COOKIE_SECURE=false                       # 走 http://localhost
SSO_DEV_FAKE_USER_ID=1001                     # 跳过真实 SSO 流程，请求都被认成这个 user_id
CORS_ALLOWED_ORIGINS=http://localhost:3000    # 前端 dev server 地址
```

`SSO_DEV_FAKE_USER_ID` 非零时 `current_user` 直接返回伪 token，**整体绕过鉴权**——这是本地开发的标准模式。生产必须设回 `0` 或不设（启动校验会拦）。

## 跑起来

```bash
uv run uvicorn src.main:app --reload --port 8001
# → http://localhost:8001/health
```

DB 在 lifespan 启动钩子里自动跑 migration（`migrations.py`），不用手动 init。

### 配合前端 dev

前端如果通过 nginx 反代以 `/be/` 前缀访问后端（参考 `datavibe-frontend/docs/DEPLOY.md` 的本地开发段），加一个 `ROOT_PATH=/be`：

```bash
ROOT_PATH=/be uv run uvicorn src.main:app --reload --host 127.0.0.1 --port 8001
```

直连 `localhost:8001` 调试时不需要。

## 测试

```bash
.venv/bin/pytest                 # 全跑
.venv/bin/pytest tests/test_x.py # 单文件
.venv/bin/pytest -k "lazy"       # 关键字过滤
```

`pyproject.toml` 里 `asyncio_mode = "auto"`，async 测试函数直接 `async def` 即可，不用 `@pytest.mark.asyncio`。

每个测试前 `tests/conftest.py` 的 autouse fixture 会把 DB 清掉，互不影响。

## 更新私有 SDK 版本

改 `private-packages.txt` 里的 tag，然后：

```bash
bash scripts/install_private.sh
```

脚本会按 tag 比对，已装的同版本会跳过。
