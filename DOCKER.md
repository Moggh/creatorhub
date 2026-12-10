# CreatorHub Docker 部署指南（linux/amd64）

本分支在原版 CreatorHub 基础上补充了面向 Linux 服务器的 Docker 支持与 GitHub Actions 自动构建（推送到 GHCR）：

- **镜像地址**：`ghcr.io/moggh/creatorhub:latest`
- **架构**：`linux/amd64`
- **内置组件**：Python 3.11 + Node.js 20（含 `crypto-js`，支持小红书 API 签名）+ 官方正式版 Google Chrome + Patchright Chromium + FFmpeg + 中文字体 + `Xvfb / Fluxbox / x11vnc / noVNC`

---

## 快速启动

1. 在服务器上新建目录并复制 [docker-compose.yml](docker-compose.yml)：

```bash
mkdir -p creatorhub && cd creatorhub
curl -fsSLO https://raw.githubusercontent.com/Moggh/creatorhub/main/docker-compose.yml
```

2. **务必修改 `docker-compose.yml` 中的默认密码**（`CREATORHUB_AUTH_PASS` 与 `VNC_PASSWORD`），然后启动：

```bash
docker compose up -d
docker compose logs -f
```

3. 打开界面：
   - **CreatorHub Web 面板**：`http://<服务器IP>:8000`（浏览器弹窗输入 `CREATORHUB_AUTH_USER` / `CREATORHUB_AUTH_PASS`）
   - **noVNC 远程桌面**：`http://<服务器IP>:6080`（输入 `VNC_PASSWORD` 连接；用于扫码登录小红书账号及手动处理滑块/设备安全验证）

> 若 GHCR 镜像包目前是私有的，需先在服务器登录 GHCR：
> `echo <你的GitHub_PAT> | docker login ghcr.io -u Moggh --password-stdin`
> 或在 GitHub 仓库 → Packages → `creatorhub` → Package settings 中将可见性改为 Public。

---

## 小红书账号登录与监控建议

1. 打开 `http://<服务器IP>:8000` 进入 **小红书 → 账号矩阵 → 添加账号 → 主站扫码登录**。
2. 切换到 `http://<服务器IP>:6080` 的 noVNC 画面，可以看到弹出的 Chrome 窗口，使用小红书 App 扫码确认即可。
3. 扫码完成后可创建：
   - **主页作品监控**：监控特定小红书博主的新发笔记，并配置 Bark / 钉钉 / Telegram 通知。
   - **评论监控**：支持按「博主近期作品」或「单条笔记」持续抓取新增评论并推送提醒。
4. 若服务器位于海外或机房 IP 容易触发风控，建议在「账号矩阵 → 代理池」为小红书账号绑定中国大陆出口住宅代理。

---

## 环境变量说明

| 变量名 | 默认值 | 说明 |
|---|---|---|
| `CREATORHUB_ALLOW_REMOTE` | `1`（镜像内） | 设为 `1` 允许非回环地址访问（默认原版代码为 `0`，仅限 `127.0.0.1`） |
| `CREATORHUB_AUTH_USER` | `admin` | HTTP Basic Auth 用户名 |
| `CREATORHUB_AUTH_PASS` | 空 | HTTP Basic Auth 密码（设非空即开启认证，`/health` 免认证） |
| `CREATORHUB_ALLOWED_HOSTS` | 空 | 可选，逗号分隔的允许访问域名/IP 白名单 |
| `ENABLE_NOVNC` | `true` | 是否启用 noVNC（关闭后 `Xvfb` 仍运行，不影响有头浏览器） |
| `VNC_PASSWORD` | 同 `CREATORHUB_AUTH_PASS` | noVNC 连接密码（标准 RFB 认证匹配前 8 位） |
| `VNC_RESOLUTION` | `1280x800x24` | 虚拟桌面分辨率 |
| `CREATORHUB_CONFIG_PATH` | `/app/data/config.yaml` | 配置文件路径（首次启动自动从 `config.example.yaml` 生成） |
| `CREATORHUB_CHROME_NO_SANDBOX` | `1`（镜像内） | 为容器内 Chrome/Chromium 追加 `--no-sandbox` 与 `--disable-dev-shm-usage` |
| `CREATORHUB_CHROME_EXTRA_ARGS` | 空 | 可选，附加给 Chrome/Chromium 的额外启动参数（空格分隔） |

---

## 安全提醒

- 长期公网访问建议在宿主机前套一层 **HTTPS 反向代理（Nginx / Caddy）**，并将 `docker-compose.yml` 中的端口绑定改为 `127.0.0.1:8000:8000` 和 `127.0.0.1:6080:6080`（或平时不用扫码时直接不映射 `6080` 端口，需要时通过 SSH 隧道 `ssh -L 6080:127.0.0.1:6080 user@server` 打开 noVNC）。
- 数据全部保存在 `./data`（包含 `config.yaml`、`creatorhub.db`、`profiles/`、`media/`）与 `./logs`，升级镜像只需 `docker compose pull && docker compose up -d`。
