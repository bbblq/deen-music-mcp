# 🎵 Deen Music MCP

为 [Deen 音乐下载器 (chongya369/music-downloader)](https://github.com/chongya369/music-downloader) 打造的**独立开源 MCP 服务 + 内网可视化 WebUI 管理面板**，支持 Docker 一键部署。

让你在 **OpenCode、Claude Code、Kimi Code、Cursor、WorkBuddy、Cherry Studio** 等任意 AI 客户端里，只需说一句「帮我下载 xxx 到飞牛音乐里」，AI 即可免登录自动搜歌、智能识别原唱并直接下载到 NAS 默认音乐目录。

- **GitHub**：[https://github.com/bbblq/deen-music-mcp](https://github.com/bbblq/deen-music-mcp)
- **Docker Hub**：`bbblq/deen-music-mcp:latest`

---

## ✨ 核心特性

- **双端口公私隔离（专为 Cloudflare Tunnel / 反代设计）**
  - `45610` 端口：纯 MCP 协议服务（`/mcp` Streamable HTTP、`/sse` SSE、`/health`），**绝不暴露管理页面或配置接口**，可安全通过 CF Tunnel 暴露到公网。
  - `45611` 端口：独立 WebUI 管理面板，**仅限局域网访问**。
- **独立 WebUI 配置后台（热更新免重启）**
  - 配置 Deen 后端地址与登录账号密码（后台自动维护 Cookie 续期）。
  - 一键同步并展示从 Deen 继承的网易云 / 酷狗 / QQ 音乐账号及 VIP 状态。
  - 查看并可选同步 Deen 全局下载目录（`output_dir`）。
  - 可选开启 **MCP 身份验证**（`Authorization: Bearer <token>` 或 `?token=<token>`）。
  - 手动填写公网暴露地址，**动态生成并一键复制**适配所有 AI 客户端的安装提示词、OpenCode JSON、标准 `mcpServers` JSON 和 CLI 命令。
- **智能原唱识别 + 多平台自动兜底**
  - 首选平台若搜到翻唱/伴奏/无版权或下载失败，自动提取原唱歌手名并切换到其他已启用平台（如酷狗 / QQ 音乐）下载正版原唱。
  - 下载后自动等待落盘并返回完整文件路径、音质和大小。

---

## 🚀 快速部署

### 方式一：直接使用 Docker Hub 镜像（推荐）

```bash
docker run -d \
  --name deen-music-mcp \
  --restart unless-stopped \
  -p 45610:45610 \
  -p 45611:45611 \
  --add-host=host.docker.internal:host-gateway \
  -v $(pwd)/data:/data \
  -e TZ=Asia/Shanghai \
  bbblq/deen-music-mcp:latest
```

### 方式二：Docker Compose 部署

```bash
git clone https://github.com/bbblq/deen-music-mcp.git
cd deen-music-mcp
docker compose up -d
```

部署完成后：
1. 在**内网浏览器**打开：`http://<你的NAS-IP>:45611`
2. 填入 Deen 地址与账号密码，点击 **「同步 Deen 状态」**，自动读取已登录的音乐账号和下载目录。
3. 填入你的公网 MCP 地址（例如通过 Cloudflare Tunnel 映射了 `45610` 的域名 `https://mcp.example.com`），按需开启「MCP 身份验证」。
4. 点击 **「保存并立即生效」**，然后在页面底部一键复制生成的 **AI 安装提示词** 发给你的 AI 即可！

---

## 🛡️ Cloudflare Tunnel 安全建议

- **只映射 `45610` 端口**（如 `http://127.0.0.1:45610`），**不要**把 `45611` 暴露到公网。
- 如果暴露到公网，建议在 WebUI 中开启 **「启用 MCP 身份验证」** 并生成随机密钥。

---

## 📄 开源协议

本项目基于 [MIT License](LICENSE) 开源，仅通过标准 HTTP API 与 Deen 音乐下载器通信，不包含任何第三方闭源组件。
