# SiteMonitor · 站点监控

Windows 桌面小挂件：同时盯着多个网站，用真实网站图标 + 红绿灯，一眼看出哪个挂了。

无边框极简窗口，支持**完整列表**和**图标条**两种形态，可切换横向 / 纵向排列。

![主界面](docs/screenshot-main.png)

<p>
<img src="docs/screenshot-mini.png" width="270" alt="极小模式">
</p>

---

## 特性

| | |
|---|---|
| 真实图标 | 自动抓取站点 favicon，支持 ICO / PNG / **SVG**（自研轻量光栅化，无需额外依赖） |
| 多站并发 | 后台线程池并发探测，界面不卡 |
| 状态灯 | 绿=正常，红=异常，黄=检查中；附响应耗时或 HTTP 状态码 |
| 极小模式 | 收成一条图标带，只留 favicon + 右上角状态点 |
| 横竖切换 | 图标条可横排或竖排，单行/单列不换行 |
| 高 DPI | 4K / 200% 缩放下按物理像素绘制，清晰不模糊 |
| 零安装 | 纯 Python 标准库 + Pillow，无第三方网络/UI 框架 |
| 记忆 | 窗口位置、模式、排列方向、站点列表全部持久化 |

## 快速开始

**依赖**：Python 3.8+、Pillow（`pip install pillow`），tkinter 为 Python 自带。

```bash
git clone https://github.com/inditecn/SiteMonitor.git
cd SiteMonitor
pip install pillow
python site_monitor.py
```

首次运行会在同目录生成 `sites.json`，窗口出现在屏幕右下角。

**不想看控制台**：双击 `启动监控.vbs`（静默启动）。换机器时改里面的 Python 路径。

## 使用

### 完整模式

| 操作 | 效果 |
|---|---|
| 拖动标题栏 | 移动窗口，位置自动记住 |
| 双击标题栏 | 立即重查全部站点 |
| 双击某行 | 浏览器打开该站 |
| 右键某行 | 打开 / 复制网址 / 单独检查 / 移除 |
| 标题栏按钮 | 刷新、置顶、极小模式、设置、关闭 |
| 滚轮 | 站点多时滚动列表 |

### 极小模式

![极小模式](docs/screenshot-mini.png)

点标题栏的「双框」按钮，窗口收成一条图标带：每个站点只留 favicon，右上角一个小圆点表示状态。

- 最右侧按钮：两条平行短线，横线=横向排列，竖线=纵向排列，点一下切换
- 悬停：气泡显示站点名 + 状态 + 延迟
- 双击图标：打开网站
- 按住拖动：移动窗口
- 右键：纵向/横向排列、退出极小模式、设置

### 状态含义

| 颜色 | 含义 |
|---|---|
| 🟢 绿 | HTTP 2xx / 3xx |
| 🔴 红 | HTTP 4xx / 5xx、连接失败、超时 |
| 🟡 黄 | 正在检查 |
| ⚪ 灰 | 尚未检查 |

## 配置

`sites.json`（与程序同目录，也可在界面里改）：

```json
{
  "interval": 30,           // 检查间隔（秒），5–3600
  "timeout": 8,             // 单站超时（秒）
  "topmost": true,          // 窗口置顶
  "mini": false,            // 极小模式
  "mini_vertical": false,   // 极小模式纵向排列
  "pos": null,              // 窗口坐标 [x, y]，null = 默认右下角
  "sites": [
    { "name": "GitHub", "url": "https://github.com" }
  ]
}
```

设置窗口里的写法：每行一个站点，`名称 | 网址`，名称可省略（自动取域名）。

`sites.example.json` 是一份可直接复制的示例。

## 工作原理

### 状态检测

```python
req = urllib.request.Request(url, headers={
    "User-Agent": UA, "Accept": "*/*", "Cache-Control": "no-cache"})
r = urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX)
code = r.status
r.read(64)      # 读 64 字节即关闭，不下载整页
```

- **方法**：HTTP GET（HEAD 在不少服务器上行为不一致）
- **判定**：状态码 200–399 为正常，其余及异常、超时为异常
- **并发**：`ThreadPoolExecutor`，最多同时 8 个站点
- **调度**：`tk.after` 定时循环，结果经队列回主线程刷新 UI
- **证书**：不校验（`CERT_NONE`），避免自签名证书误判

### 图标获取

按顺序尝试，命中即停：

1. 首页 HTML 里 `<link rel="icon">` / `apple-touch-icon` 声明的地址（含相对路径解析）
2. `/apple-touch-icon.png`
3. `/favicon.ico`

拿到二进制后：

- 常见位图交 Pillow 解码
- **SVG** 由 `svgicon.py` 现场光栅化（支持 rect / circle / ellipse / line / polygon / polyline / path，
  含 transform、`<g>` 样式继承、渐变首色；不支持 text / image / filter / clipPath）
- 成功结果缓存到 `.cache/`，14 天自动更新
- 全部失败时，用站点名首字母 + 稳定配色生成占位图标

## 文件结构

```
SiteMonitor/
├── site_monitor.py      主程序（UI、探测、调度）
├── svgicon.py           极简 SVG 光栅化器
├── app.ico              程序图标
├── sites.example.json   配置示例
├── 启动监控.vbs         无窗口启动器
├── docs/                截图
├── sites.json           本地配置（不入库）
└── .cache/              图标缓存（不入库）
```

## 常见问题

**图标不显示，只有一个字母？**
站点既没有声明 icon，`/favicon.ico` 也不可访问（404 或 403）。用浏览器打开 `站点/favicon.ico` 验证。
站点有 WAF 拦截静态资源时，程序无法绕过。

**Windows 上图标模糊？**
程序已声明 DPI 感知并按 `dpi/96` 缩放所有尺寸。若仍模糊，确认不是系统缩放叠加所致。

**任务栏里没有窗口？**
无边框窗口不注册任务栏按钮，属正常现象。用置顶开关保证它不被遮挡。

**能不能后台常驻 / 托盘图标？**
当前版本不驻留托盘，关闭即退出。

## 已知限制

- 只看 HTTP 状态码，不解析页面内容：返回 200 的报错页仍判为绿
- 不执行 JavaScript，SPA 渲染失败检测不到
- 单次失败即转红，无重试，网络抖动会短暂误报
- 不校验证书，证书过期检测不出来

## License

[MIT](LICENSE)
