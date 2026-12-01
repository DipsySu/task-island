# 任务岛 · Task Island

任务岛是一个 macOS 菜单栏应用。收起时可以看到正在进行的任务，新请求到达时会有信封和提示音。展开后，像素邮局里有人举信等你确认，有人坐在桌边读文件。窗外的天色和室内的灯光随本机时间变化。

活动与 Token 用量来自本机的 Codex、Claude Code、Grok 和 Antigravity CLI 记录。账本支持按日、周、月和累计查看；历史记录不完整时会标出已计用量。

## 在 Mac 上体验

需要 macOS 12.3 或以上、带 Swift 和 macOS SDK 的 Xcode 命令行工具，以及 Python 3。在仓库根目录运行：

```sh
./native/build.sh
./native/演示双Agent提醒.command --time dusk
```

这会启动独立演示。Codex 等待确认时，Claude 会继续读文件。点邮局底部的「播放」，可在 12 秒内看完 17:30 到 19:00 的日落，也可以随时切回本机时间。点右下角的关闭按钮结束演示。

## 连接本机活动

在要采集活动的 Mac 上运行：

```sh
python3 native/install-source.py
open native/TaskIsland.app
```

安装脚本把采集服务注册到当前用户的 LaunchAgents。首次本机安装使用回环地址。要接收 Codex 的权限请求，可另外运行以下命令，并在 Codex 里信任该提醒脚本：

```sh
python3 "$HOME/Library/Application Support/TaskIsland/service/attention.py" install
```

确认操作由对应的 Agent 会话处理。跨 Mac 配对可在来源 Mac 上用 `native/install-source.py --air-ip` 指定接收端的 Tailscale 地址，再用 `native/package-air.sh` 和来源 Mac 的 Tailscale 地址生成接收端安装包。

## 开发与验证

- `native/` 包含 SwiftUI/AppKit 客户端、Python 采集服务、测试和像素素材。
- `notch-preview/` 是早期刘海交互的网页原型。进入该目录运行 `npm ci` 和 `npm run dev` 可本地预览。

```sh
python3 -m unittest discover -s native -p 'test_*.py'
./native/TaskIsland.app/Contents/MacOS/TaskIsland --check-layout
./native/TaskIsland.app/Contents/MacOS/TaskIsland --check-room "$(mktemp -d)"
(cd notch-preview && npm run build && npm run test:sites)
```
