# 清华大学校园网自动登录工具 (`auth4.tsinghua.edu.cn`)

适用于 Windows 的清华大学校园网（深澜 Srun4K）**单文件独立 EXE** 桌面客户端与后台自动重连工具。无需安装 Python，双击即可打开可视化界面与右下角系统托盘；登录失效、切换网络或电脑休眠唤醒后自动重新登录，始终保持在线。

## 功能亮点

- **单文件绿色 EXE，开箱即用**：
  - 单个 `清华校园网自动登录.exe` 即可独立运行，无需安装 Python 或任何依赖。
  - 配置（`config.json`）与日志（`logs/autologin.log`）自动保存在 `.exe` 同目录，方便随身携带（若目录只读则自动存放到 `%LOCALAPPDATA%\TsinghuaNetAutoLogin`）。
- **托盘常驻 + 可视化设置界面**：
  - 点击窗口右上角 `×` 最小化到右下角系统托盘持续后台守护。
  - **左键单击/双击托盘图标**（或右键选择“打开设置界面”）随时打开可视化窗口。
  - 在界面中直接修改校园网账号、密码（支持显示/隐藏切换）、认证地址、检测间隔、`ac_id`、是否允许访问外网（不勾选仅访问校内 `@tsinghua`）、绕过系统代理、通知开关及 **Windows 开机自动后台启动**，点击“保存配置并应用”立即热生效。
  - 托盘右键菜单也支持一键开关开机自启、立即检查/重连和完全退出。
  - 开机自启自动以 `--minimized` 静默驻留托盘（不弹窗打扰），随时点击托盘图标即可打开界面。
- **稳定可靠的深澜 Srun4K 认证引擎**：
  - 严格对齐 `auth4.tsinghua.edu.cn` 现网协议（`rad_user_info` 状态检查 + 自动探测 `ac_id`/IP + `get_challenge` + `HMAC-MD5` / `XXTEA xEncode` / 自定义 Base64 / `SHA1 chksum` + `srun_portal`）。
  - 默认绕过系统代理直连认证网关，兼容各类代理软件。
  - 监听 Windows 休眠唤醒事件（`WM_POWERBROADCAST`）与系统时间跳跃，合盖唤醒后快速重连。
  - 内置 12 秒防刷冷却（避免 `E2532`）与凭据错误 5 分钟退避（避免 `E2533` 账号锁定）。

## 快速使用（推荐：直接运行单文件 EXE）

1. 从 [Releases](https://github.com/fkiliver/tsinghua-net-autologin/releases) 下载 `清华校园网自动登录.exe`（或按下方说明自行打包）。
2. **双击运行 `清华校园网自动登录.exe`**，在界面的 **账号与监控配置** 区域填写你的清华大学校园网账号和密码，点击 **保存配置并应用**。
3. 勾选 **Windows 开机自动后台启动**（或在右下角托盘右键勾选 **开机自动启动**），此后每次开机都会自动静默驻留托盘并保持校园网在线。
4. 点击窗口右上角 `×` 即可隐藏到托盘后台运行；随时点击托盘图标重新打开界面查看流量/状态、修改账号密码或开关开机自启。

## 从源码运行或自行打包 EXE

### 环境要求

- Windows 10 / 11
- Python 3.10+
- `pip install pywin32`（用于系统托盘图标与休眠唤醒监听）
- 如需打包单文件 EXE：`pip install pyinstaller pillow`

### 自行打包单文件 EXE

```powershell
python build_exe.py
```

打包完成后会生成 `清华校园网自动登录.exe`（同时保留在 `dist\清华校园网自动登录.exe`）。

### 源码与命令行用法

```powershell
# 启动可视化界面（同时常驻托盘）
python tsinghua_auth.py --start-gui

# 静默最小化到系统托盘启动
python tsinghua_auth.py --start-tray

# 安全退出正在运行的界面/托盘程序
python tsinghua_auth.py --stop

# 查看当前登录状态
python tsinghua_auth.py --status

# 立即检查一次，若登录失效则自动登录
python tsinghua_auth.py --once

# 在终端持续运行守护（无界面）
python tsinghua_auth.py --daemon
```

> `config.json`、`logs/` 与打包产物 `*.exe` 均已加入 `.gitignore`，不会被提交到源码仓库。
