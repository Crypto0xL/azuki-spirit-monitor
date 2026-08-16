AZUKI SPIRIT MONITOR

作用
----
监控 OpenSea 的 Azuki 系列，筛选 Type=Spirit。
当挂售价严格低于 25 ETH 时，通过 Telegram 提醒。

文件
----
azuki_spirit_monitor.py
requirements.txt

需要配置
--------
1. TELEGRAM_BOT_TOKEN
2. TELEGRAM_CHAT_ID

可选
----
OPENSEA_API_KEY
如果不填，程序会尝试通过 OpenSea 官方接口获取 instant free-tier API key。

PRICE_THRESHOLD_ETH
默认 25

CHECK_INTERVAL_SECONDS
默认 60 秒

电脑/服务器运行示例
------------------
pip install -r requirements.txt

Linux/macOS:
export TELEGRAM_BOT_TOKEN="你的bot token"
export TELEGRAM_CHAT_ID="你的chat id"
python azuki_spirit_monitor.py

Windows PowerShell:
$env:TELEGRAM_BOT_TOKEN="你的bot token"
$env:TELEGRAM_CHAT_ID="你的chat id"
python .\azuki_spirit_monitor.py

注意
----
程序本身只有在某台设备/云服务器持续运行时才会持续监控。
不要把 Telegram Bot Token、钱包私钥或助记词发到公开地方。
本程序不需要钱包私钥，也不会自动购买 NFT。
