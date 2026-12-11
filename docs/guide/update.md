# 版本更新

镜像发布后，任选一种方式更新。数据保存在 `flashtrip-data` 卷中，不会随容器删除丢失。

::: danger 关键前提
**必须沿用首次部署的 `FLASHTRIP_SECRET_KEY`**，否则已加密的 API Key 无法解密。
:::

## 一键脚本

自动继承旧容器的环境变量、端口、卷与重启策略，启动失败自动回滚：

```bash
sh scripts/update.sh
```

## 单行命令

不依赖仓库，参数按实际部署调整：

```bash
docker pull ghcr.io/sunny-335/flashtrip:latest \
  && docker rm -f flashtrip \
  && docker run -d --name flashtrip -p 8000:8000 \
     -v flashtrip-data:/data -e TZ=Asia/Shanghai \
     -e FLASHTRIP_SECRET_KEY="<与首次部署一致>" \
     --restart unless-stopped ghcr.io/sunny-335/flashtrip:latest
```

## Docker Compose

```bash
docker compose pull && docker compose up -d --force-recreate
```

## 更新后确认

```bash
docker exec flashtrip curl -fsS http://127.0.0.1:8000/api/v1/health
```

容器启动时会自动执行数据库迁移（`alembic upgrade head`），无需手动操作。

## 在应用内检查更新

「设置 → 版本与更新」会自动对比远端最新版本；有新版本时点「立即更新」会弹出
已按当前部署填好端口与主密钥的更新命令，复制到服务器粘贴执行即可。

## 镜像标签

标签为语义化版本（开发期 `0.x.y`），可用标签：

- `0.1.0`：精确版本，内容不可变，适合固定部署
- `0.1`：次版本浮动标签，随 0.1.x 自动前移
- `latest`：main 分支最新构建

生产部署建议固定到精确版本（如 `0.1.0`），升级时再显式改版本号。
