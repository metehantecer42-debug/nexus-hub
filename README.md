# mc1h OSINT Telegram Bot

NullGPT-style OSINT bot using open-source tools.

## Features

| Command | Description | Tool |
|---------|-------------|------|
| `/username <name>` | Username search 400+ sites | Sherlock / Maigret |
| `/email <addr>` | Email account lookup 120+ platforms | Holehe |
| `/phone <number>` | Phone number intelligence | phonenumbers |
| `/ip <addr>` | IP geolocation & ISP info | ip-api.com |
| `/whois <domain>` | Domain registration info | python-whois |
| `/dns <domain>` | DNS records (A/AAAA/MX/NS/TXT) | dnspython |
| `/breach <email>` | Data breach check | HaveIBeenPwned |
| `/headers <url>` | HTTP security header analysis | httpx |
| `/hash <text>` | Hash generator (MD5/SHA1/SHA256/512) | hashlib |

## Setup

```bash
# Install dependencies
pip install -r requirements.txt

# Set bot token
export BOT_TOKEN="your_telegram_bot_token"

# Optional: HaveIBeenPwned API key
export HIBP_API_KEY="your_hibp_key"

# Optional: ipinfo.io token (raises rate limit)
export IPINFO_TOKEN="your_token"

# Run
python bot.py
```

## VPS Deployment

```bash
# systemd service
sudo cp osint-bot.service /etc/systemd/system/
sudo systemctl enable osint-bot
sudo systemctl start osint-bot
```
