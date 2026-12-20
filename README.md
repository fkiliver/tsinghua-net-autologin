# 清华大学校园网自动登录工具 (`auth4.tsinghua.edu.cn`)

适用于 Windows 的清华大学校园网（深澜 Srun4K）可视化桌面客户端与后台自动重连工具。提供清爽的图形界面查看状态、修改账号密码与实时日志，并整合 Windows 系统托盘常驻守护；一旦登录失效、切换网络或电脑从休眠唤醒，自动重新登录并保持在线。

## 功能亮点

- **可视化主界面**（Python 标准库 `tkinter`，零第三方 GUI 依赖）：
  - 实时显示登录状态（绿/黄/灰/红指示灯）、当前账号、本机 IP、已用流量、在线时长、账户余额、在线设备数与累计自动重连次数。
  - 直接在界面中编辑认证地址、账号、密码（支持显示/隐藏切换）、外网/仅校内切换、检测间隔、`ac_id`、绕过系统代理、通知开关及 Windows 开机自启，点击“保存配置并应用”立即热生效。
  - 内置实时彩色运行日志面板，并支持一键立即检查/登录与安全注销下线。
- **系统托盘后台常驻**：
  - 点击窗口右上角关闭按钮默认最小化到右下角系统托盘继续后台监测（不占任务栏）。
  - 双击托盘图标或再次双击 `启动自动登录.bat` 即可立即唤出主界面。
  - 开机自启自动以 `--minimized` 静默驻留托盘，不弹窗打扰。
- **稳定可靠的深澜 Srun4K 认证引擎**：
  - 对齐 `auth4.tsinghua.edu.cn` 现网协议（`rad_user_info` 状态检查 + 自动探测 `ac_id`/IP + `get_challenge` + `HMAC-MD5` / `XXTEA xEncode` / 自定义 Base64 / `SHA1 chksum` + `srun_portal`）。
  - 默认绕过系统代理直连认证网关，兼容各类代理软件。
  - 监听 Windows 休眠唤醒事件（`WM_POWERBROADCAST`）与系统时间跳跃，合盖唤醒后快速重连。
  - 内置 12 秒防刷冷却（避免 `E2532`）与凭据错误 5 分钟退避（避免 `E2533` 账号锁定）。

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `gui_app.py` | 可视化图形界面 + Windows 系统托盘常驻主程序 |
| `tsinghua_auth.py` | 核心认证与守护引擎（纯 Python 标准库，支持命令行操作） |
| `tray_app.pyw` | 无黑框双击入口（转发启动 `gui_app.py`） |
| `config.example.json` | 配置文件模板（首次运行会自动复制为 `config.json`） |
| `启动自动登录.bat` | 双击打开可视化界面并常驻系统托盘（若已在后台运行则唤出窗口） |
| `停止自动登录.bat` | 安全退出正在运行的界面与后台托盘守护 |
| `查看状态.bat` | 在命令行查看当前校园网在线状态、IP、流量及最近日志 |
| `安装开机自启.bat` | 一键添加 Windows 当前用户开机自启（静默驻留托盘，无需管理员权限） |
| `卸载开机自启.bat` | 一键移除开机自启 |

## 环境要求

- Windows 10 / 11
- Python 3.10+（内置 `tkinter`，直接运行即可打开可视化界面）
- 推荐安装 `pywin32`（`pip install pywin32`）以启用系统托盘图标与休眠唤醒事件监听；未安装时主界面与自动重连功能仍可正常使用

## 快速使用

1. **双击 `启动自动登录.bat`** 打开可视化主界面（首次运行会自动由 `config.example.json` 生成 `config.json`）。
2. 在界面的 **账号与监控配置** 区域填入你的清华校园网账号和密码，点击 **保存配置并应用**。
3. 勾选 **Windows 开机自动后台启动**（或双击 `安装开机自启.bat`），之后每次开机都会自动在右下角托盘静默运行，登录失效自动重连。
4. 点击右上角关闭按钮即可最小化到托盘继续后台运行；如需完全退出，点击界面右下角 **完全退出** 或右键托盘图标选择 **完全退出**。

> `config.json` 和 `logs/` 已加入 `.gitignore`，不会被提交到 Git 仓库。

## 命令行用法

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

# 设置 / 取消 Windows 开机自启
python tsinghua_auth.py --install-startup
python tsinghua_auth.py --uninstall-startup
```
