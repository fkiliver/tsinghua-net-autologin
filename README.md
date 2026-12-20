# 清华大学校园网自动登录工具 (`auth4.tsinghua.edu.cn`)

适用于 Windows 的清华大学校园网（深澜 Srun4K）后台自动登录与断线重连工具。常驻系统托盘运行，定时检测登录状态；一旦登录失效、切换网络或电脑从休眠唤醒，自动重新登录并保持在线。

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `config.example.json` | 配置文件模板（首次使用请复制为 `config.json` 并填入自己的账号密码） |
| `tray_app.pyw` | Windows 系统托盘常驻程序（无黑框后台运行，带状态指示图标与右键菜单） |
| `tsinghua_auth.py` | 核心认证与守护引擎（纯 Python 标准库，零外部依赖，支持命令行操作） |
| `启动自动登录.bat` | 双击立即在后台启动托盘常驻程序 |
| `停止自动登录.bat` | 安全退出正在运行的后台托盘程序 |
| `查看状态.bat` | 查看当前校园网在线状态、IP、已用流量、开机自启状态及最近日志 |
| `安装开机自启.bat` | 一键添加到 Windows 当前用户开机自启（无需管理员权限） |
| `卸载开机自启.bat` | 一键移除开机自启 |
| `logs/autologin.log` | 自动轮转的运行日志（最大 2MB × 3 份，已加入 `.gitignore`） |

## 环境要求

- Windows 10 / 11
- Python 3.10+（核心守护引擎 `tsinghua_auth.py` 零外部依赖）
- 可选：`pywin32`（`pip install pywin32`，用于显示系统托盘图标；未安装时会自动降级为无界面后台静默守护）

## 快速使用

1. **创建配置文件**：将 `config.example.json` 复制为 `config.json`（首次运行也会自动生成），并修改其中的 `username` 和 `password`：
   ```json
   {
     "auth_host": "auth4.tsinghua.edu.cn",
     "username": "your_username",
     "password": "your_password",
     "domain": "",
     "ac_id": "auto",
     "check_interval_seconds": 15,
     "retry_interval_seconds": 12,
     "auth_error_backoff_seconds": 300,
     "timeout_seconds": 8,
     "bypass_system_proxy": true,
     "show_notifications": true
   }
   ```
   > 配置文件支持热重载：修改并保存 `config.json` 后会自动生效，无需重启程序。`config.json` 已加入 `.gitignore`，不会被提交到 Git 仓库。
2. **启动后台守护**：双击 `启动自动登录.bat`，右下角任务栏托盘会出现状态圆点图标：
   - **绿色**：校园网在线正常
   - **黄色**：正在检测 / 自动重新登录中
   - **灰色**：尚未接入校园网（等待连接，接入后立即自动登录）
   - **红色**：认证异常（例如密码错误或超出设备数量限制）
3. **设置开机自动运行**：双击 `安装开机自启.bat`（或右键托盘图标勾选“开机自动启动”），即可每次开机自动在后台常驻。

## 托盘右键菜单功能

- **立即检查 / 重新登录**：不等检测周期，马上检查并在失效时重连
- **查看详细状态**：弹窗显示当前账号、IP、已用流量、在线时长、余额和累计重连次数（双击托盘图标也可打开）
- **编辑配置文件**：用记事本打开 `config.json`，保存后自动生效
- **查看运行日志**：用记事本打开 `logs/autologin.log`
- **开机自动启动**：一键开启或关闭开机自启
- **退出**：安全停止后台监测并移除托盘图标

## 命令行用法

```powershell
# 查看当前登录状态
python tsinghua_auth.py --status

# 立即检查一次，若登录失效则自动登录
python tsinghua_auth.py --once

# 在当前终端持续运行守护
python tsinghua_auth.py --daemon

# 后台启动 / 停止系统托盘程序
python tsinghua_auth.py --start-tray
python tsinghua_auth.py --stop

# 设置 / 取消 Windows 开机自启
python tsinghua_auth.py --install-startup
python tsinghua_auth.py --uninstall-startup
```

## 技术特性

- 协议对齐 `auth4.tsinghua.edu.cn` 深澜 Srun4K 认证流程（`rad_user_info` 状态检查 + 自动探测 `ac_id`/IP + `get_challenge` + `HMAC-MD5` / `XXTEA xEncode` / 自定义 Base64 / `SHA1 chksum` + `srun_portal`）。
- 默认绕过系统代理（`bypass_system_proxy: true`），即使开启代理软件也能直连校园网认证网关。
- 监听 Windows 休眠唤醒事件（`WM_POWERBROADCAST`）与系统时间跳跃，合盖/睡眠唤醒后自动快速恢复网络。
- 内置防高频重试冷却与凭据错误退避保护，避免触发深澜 10 秒防刷（`E2532`）或 5 分钟密码锁定（`E2533`）。
- 支持仅校内访问切换：默认 `domain: ""` 访问外网；若只需校内免费流量可将 `config.json` 中 `domain` 设为 `"@tsinghua"`。
