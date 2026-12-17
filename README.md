# 瞬旅 FlashTrip

AI 驱动的自研多功能旅行规划应用。单镜像部署，首次启动自动创建管理员，登录后完成 AI 连接配置即可使用。

完整文档：[NY 文档中心 · 瞬旅 FlashTrip](https://docs.nxxy335.top/FlashTrip/)（部署、功能、设置、离线与 FAQ）。

## 技术栈

| 层 | 选型 |
| --- | --- |
| 前端 | Vue 3 + Vite + TypeScript + Tailwind CSS v4 + MapLibre GL JS + PWA |
| 后端 | Python 3.12 + FastAPI + SQLAlchemy 2.0 + Alembic |
| 数据 | SQLite 单文件（`/data/flashtrip.db`，零配置）；可选 Redis（一个连接串 `FLASHTRIP_REDIS_URL`） |
| AI | 小米 MiMo / 通义千问 / DeepSeek / Kimi / OpenAI / 自定义 OpenAI 兼容端点 |
| 地图 | 高德 / 天地图，预设元数据自动带出署名与审图号；路线与导航支持高德、腾讯、百度导航深链 |
| 文档 | 独立维护于 [NY 文档中心 · 瞬旅](https://docs.nxxy335.top/FlashTrip/)，不参与应用镜像 |
| 部署 | GitHub Actions → GHCR 单镜像，支持 `docker run` 与 Docker Compose |

协议：MIT。信息架构参考 [TREK](https://github.com/liketrek/TREK)，未使用其 AGPL 源码，见 `NOTICE.md`。

## 快速开始

```bash
docker run -d --name flashtrip \
  -p 8000:8000 \
  -v flashtrip-data:/data \
  -e TZ=Asia/Shanghai \
  --restart unless-stopped \
  ghcr.io/sunny-335/flashtrip:latest
```

无需任何额外配置：默认 SQLite，首次启动自动完成安装。

```bash
# 查看一次性输出的管理员初始密码（仅首次启动打印）
docker logs flashtrip | grep -A5 "首次启动初始化完成"
```

日志样例（**敏感信息，仅输出一次**）：

```
==================================================================
 瞬旅 FlashTrip · 首次启动初始化完成（管理员账号已自动创建）
   用户名：admin
   初始密码：Kq9#mZ2!vTn7xP$w
   ⚠ 敏感信息：仅本次输出，请立即保存；首次登录后会强制修改密码。
==================================================================
```

浏览器打开 `http://localhost:8000/`：

1. 用上面的账号登录，**必须先修改初始密码**（不可关闭的弹窗）。
2. 首次进入弹出 **AI 连接配置**：选择供应商、填写接口地址与密钥、探测模型；
   可点「稍后配置」跳过，之后在「设置 → 人工智能」补配。
3. 主密钥在首次启动时自动生成并持久化到 `/data/config.json`，后续启动复用，**不会出现在日志里**。

健康检查分两个口径：`/api/v1/health/live` 只看进程存活（镜像 HEALTHCHECK 用它，不查数据库），
`/api/v1/health/ready` 要求数据库可用（未就绪返回 503，供反代摘流），`/api/v1/health` 返回完整明细。

> 容器默认监听 8000。仅更换宿主机端口用 `-p 6781:8000`；如需容器内一并改端口，加 `-e FLASHTRIP_PORT=6781` 并配合 `-p 6781:6781`。反向代理目标须与容器内端口一致，否则返回 502。宿主端口与容器端口不同时再设置 `-e FLASHTRIP_HOST_PORT=6781`，设置页生成的更新命令才会保留正确的映射。

### 数据库与 Redis（可选）

数据库固定为 SQLite，数据在 `/data/flashtrip.db`，**无需也无法切换 MySQL / PostgreSQL**。Redis 为可选缓存 / 事件总线，只有一个连接串变量：

```bash
# 无密码（本地 / 内网 Docker 最常见）
FLASHTRIP_REDIS_URL=redis://172.17.0.1:6379/0

# 有密码、无用户名（密码前的冒号不能省）
FLASHTRIP_REDIS_URL=redis://:yourpassword@172.17.0.1:6379/0

# 用户名 + 密码（Redis 6+ ACL）
FLASHTRIP_REDIS_URL=redis://default:yourpassword@172.17.0.1:6379/0
```

留空即不启用 Redis，回退到进程内事件总线。Compose 内置一个可选 Redis 服务：

```bash
echo 'FLASHTRIP_REDIS_URL=redis://redis:6379/0' >> .env
docker compose --profile redis up -d
```

完整的变量清单见 [.env.example](.env.example)，部署细节见[文档](https://docs.nxxy335.top/FlashTrip/guide/quickstart)。


## 更新

镜像发布后，任选一种方式更新。数据与自动生成的主密钥都保存在 `flashtrip-data` 卷中（`/data/config.json`），不会随容器删除丢失；若你显式设置了 `FLASHTRIP_SECRET_KEY`，更新时必须沿用同一个值。

一键脚本（自动继承旧容器的环境变量、端口、卷与重启策略，启动失败自动回滚）：

```bash
sh scripts/update.sh
```

单行命令（不依赖仓库，参数按实际部署调整）：

```bash
docker pull ghcr.io/sunny-335/flashtrip:latest && docker rm -f flashtrip && docker run -d --name flashtrip -p 8000:8000 -v flashtrip-data:/data -e TZ=Asia/Shanghai --restart unless-stopped ghcr.io/sunny-335/flashtrip:latest
```

使用 compose：

```bash
docker compose pull && docker compose up -d --force-recreate
```

更新后确认：`docker exec flashtrip curl -fsS http://127.0.0.1:8000/api/v1/health/ready`

设置页「版本与更新」生成的命令里，`-p 宿主端口:容器端口` 分别来自 `FLASHTRIP_HOST_PORT`（留空回退 8000）与 `FLASHTRIP_PORT`。

## 功能

- **行程**：每日时间线三栏拖拽、地点/交通卡片、开始/时长/结束联动、冲突标红与 AI 重排、自动保存与快捷键
- **预算与家庭**：总预算及分类预算、家庭成员与儿童标记、常用出行人员和多人费用分摊
- **地图与路线**：高德/天地图底图、POI 与地理编码、路线规划；地图地点可选择高德/腾讯/百度导航
- **天气邮件**：天气与建议先预览，手动发送或按出发前设置提醒；支持旅行中每日天气邮件
- **对象存储**：本地、阿里云 OSS、Amazon S3 兼容存储可选
- **业务**：预定、交通、费用（多人/儿童/家庭智能分账）、物品清单、瞬间（图片上传、逐条对外可见性）
- **视图**：仪表盘、足迹地图、行程记忆、协作成员与细粒度权限、邀请链接（首次设密 / 强制改密）
- **AI**：全局悬浮助手，只读工具直用、写操作二次确认、不可逆删除与对外公开 / 批量修改需「是/否」确认；出行前天气建议邮件
- **分享**：公开只读链接，含每日行程与路线地图，可含交通、酒店、物品、可选费用与公开瞬间
- **其他**：PWA 离线（应用壳与已访问数据缓存、独立离线页）、深浅色/跟随系统主题、手机/平板/PC 三端、备份导入导出与定时备份、PDF/ICS 导出

## 本地开发

```bash
cd backend
python -m pip install uv && uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000

cd frontend
pnpm install --allow-build=esbuild --allow-build=vue-demi
pnpm dev
```

前端产物由 `pnpm build` 生成到 `frontend/dist/`，生产时由 FastAPI 托管。

## 配置

| 位置 | 内容 |
| --- | --- |
| `/data/config.json` | 权威配置：SQLite 连接、安装状态、`install_id`、`secret_key`、首次引导状态（原子写入 + DB 镜像） |
| DB `app_config` | 配置镜像，config.json 丢失时用于恢复 |
| 环境变量 | `FLASHTRIP_` 前缀：`SECRET_KEY` / `ADMIN_USERNAME` / `ADMIN_PASSWORD` / `DATABASE_URL`（仅 sqlite）/ `REDIS_URL` / `PORT` / `HOST_PORT` / `DATA_DIR` / `STATIC_DIR` / `LOG_LEVEL` / `TZ` / `VERSION` |
| 加密列 | LLM / 地图 / 邮件 / 天气密钥用 Fernet 加密，主密钥存于 config.json 或 `FLASHTRIP_SECRET_KEY` |

主密钥丢失后密文不可解，必须备份 `/data` 卷。API Key 只在首次引导或设置页填写，不进镜像、不进仓库。

## 目录

```
backend/    FastAPI 应用、模型、迁移、服务、测试
frontend/   Vue 3 SPA（含 Service Worker 离线能力）
scripts/    容器入口、镜像探测、本地构建与更新脚本
.github/    CI/CD（GHCR 单镜像）
deploy/     外部 Redis 连接示例
```

文档不在本仓库维护，统一在 [NY 文档中心 /FlashTrip/](https://docs.nxxy335.top/FlashTrip/)。

## 运维要点

| 现象 | 处理 |
| --- | --- |
| 反向代理 502 | 容器内端口与映射/反代目标不一致；用 `docker exec flashtrip curl -fsS http://127.0.0.1:8000/api/v1/health/live` 确认进程存活，再看 `/health/ready` 是否就绪 |
| SSE 流式中断 | 反代需 `proxy_buffering off;`、`proxy_read_timeout 300s;`、`proxy_http_version 1.1;` |
| `/api/*` 返回 index.html | 静态托管注册顺序必须为 API → `/assets` → catch-all |
| SQLite `database is locked` | 单进程 uvicorn + WAL；禁止 `--workers>1` |
| 数据库短暂不可用 | 存活探针不查库，容器不会因此反复重启；就绪探针返回 503，交给编排系统摘流 |
| 切换底图后标记消失 | `setStyle()` 为破坏性操作，需相机快照与 overlay 重放 |
| 重启后管理员被重新创建 | 确认 `/data` 卷持久化且 `config.json` 存在；初始化只在 `installed=false` 时执行 |
| 忘记初始密码 | 在容器内执行 `python -m app.cli admin:reset` 重置为新的随机密码（仅输出一次） |
