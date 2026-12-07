# PriceAlertBot 价格预警机器人（服务器版）

在 Telegram 里标记美股 / 加密货币的关键价格，价格到了自动推送给你。
部署在 Linux 服务器上，24 小时运行，开机自启，崩溃自动重启。

```
你：/add BTCUSDT 100000 突破前高
机器人：加密货币 BTC/USDT 现价 97,532.1（Binance.US）
        ✅ #1 ⬆️ 涨到 100,000 时提醒（距现价 +2.53%）

……价格到了……

机器人：🔔 价格提醒
        BTC/USDT ⬆️ 涨到 100,000
        现价：100,012.5（Binance.US）
        📝 突破前高
```

---

## 部署到服务器

### 0. 准备：创建一个 Telegram 机器人（已经有了就跳过）

1. 在 Telegram 里搜索 **@BotFather**（认准蓝色认证标），点 Start
2. 发送 `/newbot`，按提示起名字（用户名必须以 `bot` 结尾）
3. BotFather 会给你一串 **token**，类似 `123456789:AAExxxx…`。这是机器人的密码，**不要泄露给别人**。

### 1. 安装需要的软件

以 Ubuntu / Debian 为例：

```bash
sudo apt update && sudo apt install -y python3 python3-venv git gh
```

### 2. 登录 GitHub（这个仓库是私有的，要登录才能下载）

```bash
gh auth login
```

按提示选择：`GitHub.com` → `HTTPS` → `Y`（用 GitHub 账号登录 git）→ `Login with a web browser`。
服务器没有浏览器，没关系：它会显示一个 8 位验证码，在**你自己电脑的浏览器**打开
<https://github.com/login/device>，输入验证码并授权即可。

### 3. 下载代码并启动

```bash
gh repo clone BXYLYF/price-alert-bot ~/price-alert-bot
cd ~/price-alert-bot
python3 main.py
```

第一次运行会自动安装依赖（1-2 分钟），然后进入**配置向导**：
粘贴 token → 去 Telegram 给机器人点 Start（自动识别你的账号）→ 选时区 → 启动后台推送。完成 ✅

之后退出 SSH 也没关系，机器人会作为 **systemd 服务**一直在后台运行。

> ⚠️ **同一个机器人同时只能运行一份。** 如果你之前在自己电脑上运行过，记得先在电脑上停掉：
> `python main.py stop`

### 更新代码

以后代码有更新时，在服务器上运行：

```bash
cd ~/price-alert-bot && git pull && python3 main.py restart
```

配置和提醒存放在别的目录，更新代码不会丢失。

---

## 管理命令

不带参数运行会打开菜单（按数字选择），也可以直接带命令：

| 命令 | 作用 |
|---|---|
| `python3 main.py` | 打开交互菜单 |
| `python3 main.py setup` | 配置向导（改 token、重新绑定账号、改时区） |
| `python3 main.py start` | 启动后台推送，并开启开机自启 |
| `python3 main.py stop` | 停止后台推送，并取消开机自启 |
| `python3 main.py restart` | 重启（改了配置或更新了代码之后用） |
| `python3 main.py status` | 查看是否在运行、绑定了谁、有几条提醒 |
| `python3 main.py logs` | 查看最近的运行日志 |
| `python3 main.py test` | 给你的 Telegram 发一条测试消息 |
| `python3 main.py run` | 在当前窗口运行（调试用，Ctrl+C 停止） |

## 在 Telegram 里使用

| 命令 | 说明 | 例子 |
|---|---|---|
| `/add 代码 价格 [备注]` | 添加提醒，可以一次写多个价格 | `/add AAPL 230 260 箱体上下沿` |
| `/list` | 查看所有提醒，以及离现价还差多少 | |
| `/del 编号` | 删除提醒，可以写多个；`/del all` 全部删除 | `/del 3 5` |
| `/price 代码` | 查现价，可以写多个 | `/price ETHUSDT TSLA` |

**代码写法**：
- 加密货币**必须带计价币**：`BTCUSDT`、`ETH/USDT`、`SOL-USD`
- 美股直接写：`AAPL`、`TSLA`、`BRK.B`
- ⚠️ 只写 `BTC` 会被当成美股（美股真有一只代码叫 BTC 的比特币 ETF，价格约 $20）

**方向自动判断**：目标价高于现价时，涨到目标价提醒；低于现价时，跌到目标价提醒。
每条提醒**只触发一次**，触发后自动删除。

---

## 文件说明

**代码**（就是这个仓库）：

| 文件 | 作用 |
|---|---|
| `main.py` | 入口：第一次运行时自动创建虚拟环境、安装依赖 |
| `cli.py` | 交互菜单和各个管理命令 |
| `wizard.py` | 配置向导 |
| `service.py` | 后台运行、开机自启（Linux 用 systemd） |
| `config.py` | 配置文件的位置和读写 |
| `bot.py` | 机器人本体：处理 Telegram 命令、定时检查价格 |
| `prices.py` | 查价格（加密货币：Binance / Binance.US / Coinbase；美股：雅虎财经） |
| `storage.py` | 保存价格提醒 |

**数据**（和代码分开存放）：`~/.config/pricebot/`（用 root 运行就是 `/root/.config/pricebot/`）

里面有 `config.json`（配置，含 token）、`alerts.json`（你的提醒）、`pricebot.log`（日志）。
这些文件不会上传到 GitHub。

---

## 常见问题

**Q：日志里出现"Binance 屏蔽了服务器所在地区"？**
正常现象。Binance 主站屏蔽美国 IP，程序会自动改用 Binance.US 或 Coinbase，不影响使用。

**Q：价格瞬间插针到了我的价位又回去了，为什么没提醒？**
机器人是每隔一段时间（加密货币 20 秒、美股 60 秒）查一次最新价，两次检查之间的瞬间波动可能会错过。
可以在 `config.json` 里调小 `crypto_check_seconds` / `stock_check_seconds`，改完运行 `restart`。
美股不建议低于 30 秒（雅虎会限流）。

**Q：美股晚上/周末会检查吗？**
只在纽约时间工作日 4:00–20:00（含盘前盘后）检查。休市时价格不变，检查也没意义。

**Q：提示"创建虚拟环境失败"？**
运行 `sudo apt install -y python3-venv`，然后重新运行。

**Q：换了服务器，提醒怎么带过去？**
把旧服务器数据目录里的 `alerts.json` 复制到新服务器的数据目录即可。

**Q：数据准吗？**
加密货币来自交易所官方接口，是实时的。美股来自雅虎财经，延迟通常在 1 分钟以内，
但它是非官方接口，偶尔可能不稳定。用来做预警够用，但不要用于自动交易。

**Q：在自己电脑上能跑吗？**
可以，代码同时支持 Windows 和 Linux 电脑，命令都一样（Windows 上把 `python3` 换成 `python`）。
不过电脑休眠或关机时机器人也会停，想 24 小时不间断还是放服务器上。
