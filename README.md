# ADB 设备监视器

实时显示 `adb devices -l` 的状态。提供**纯桌面独立程序**：一个正常主窗口和一个可置顶、可拖动的悬浮小窗，两者可切换；不需要浏览器和本地服务。Python 标准库实现，默认每 500ms 刷新一次。

> 推荐入口：`desktop.py`。仓库里保留的 `server.py` / `index.html` / `floating.py` 是早期的网页版实现，供参考。

## 桌面版用法

```bat
python desktop.py              :: 打开主窗口
python desktop.py --floating   :: 只打开悬浮窗
```

主窗口点「打开悬浮窗」后，主窗口缩到任务栏（比托盘更省资源，无需常驻图标）；悬浮窗点「主界面」可切回。悬浮窗可在任意位置拖动，位置会记住。打包成 exe 后参数用法相同。

程序使用常驻的 `adb track-devices` 监听设备变化，只在设备变化时查询一次详细信息，不会按刷新频率反复启动 adb 进程，因此鼠标不会一直显示加载圈。界面上的刷新频率只控制“在线”文字的闪动速度。`adb_devices.ico` 是在第一版文字字标基础上重画的：大图标分两行，绿色大字 `adb` + 白色小字 `monitor`（无短横）；40px 及以下的任务栏小图标以微软「你的手机」/ Phone Link 的原始 256px 图标为形状模板（旧版 white outline 版本），把白色线框替换为绿色系渐变，圆角/边框/缺口形状完全保留；采用与 Edge 图标相同的渲染方式——每个尺寸原生绘制、平滑渐变、半透明抗锯齿边缘，颜色过渡自然无明显色阶，小尺寸依然清晰。每个尺寸（16/20/24/32/36/40/48/64/96/128/180/256）都独立绘制，圆角描边四周留有安全边距，不裁切、不缩放。

## 功能

- 实时设备列表：序列号、型号、product、transport_id、USB/Wi-Fi、已连接时长
- 状态统计：总数 / 在线 / 离线 / 未授权
- 状态变化记录：接入、断开、状态切换
- 刷新频率可调：250ms / 500ms / 1s / 2s
- 网页支持搜索、复制序列号、查看 adb 原始输出
- 悬浮窗：始终置顶、可拖动、可收起、右键调透明度与刷新率
- “在线”文字每次刷新会消失一下再出现（窗口尺寸不变）

## 直接使用（需要本机 Python 和 adb）

```bat
start.cmd        :: 启动网页后台并自动打开浏览器
floating.cmd     :: 启动置顶悬浮窗
```

`floating.cmd` 会自动寻找带 tkinter 的 Python 解释器。如果找不到，请先安装 Python 3（勾选 tkinter）。

## 配置

首次运行会生成 `config.json`：

```json
{
  "adb_path": "",
  "interval_ms": 500
}
```

`adb_path` 留空时自动查找系统里的 adb；也可以填绝对路径。可以把 `config.example.json` 复制成 `config.json` 作为起点。

程序也支持包内自带的 adb：把 `adb.exe`、`AdbWinApi.dll`、`AdbWinUsbApi.dll` 放到 `tools/` 目录，会优先使用。

## 打包成免安装便携版

需要安装 PyInstaller：

```bat
pip install pyinstaller
pyinstaller --onefile --console  --name server   server.py
pyinstaller --onefile --windowed --name floating floating.py
```

然后把 `server.exe`、`floating.exe`、`index.html`、`tools\adb.exe` 及两个 DLL、三个 `.cmd` 启动脚本和说明文件放进同一个文件夹，压缩即可分发。对方无需安装 Python 或 adb。

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `server.py` | 后台轮询 adb，提供网页和 SSE 接口 |
| `index.html` | 网页完整面板 |
| `floating.py` | Tkinter 置顶悬浮窗 |
| `launch_floating.py` | 寻找带 tkinter 的 Python 并启动悬浮窗 |
| `start.cmd` / `floating.cmd` | Windows 启动脚本 |

## 注意

- 手机需开启「USB 调试」并在连接弹窗中点「允许」
- 网页默认端口 8765，被占用时自动尝试到 8785
- 悬浮窗同一时间只允许一个实例
