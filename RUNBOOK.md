# Runbook — your part

Everything here is paper trading: the system never touches your Trade Republic account. Replace `<vps>` with your
server's address.

**Status, 27 Nov 2026:** steps 2 to 5 were done for you over SSH. Cron runs every 15 minutes, and the first build was
due that evening at 16:45 New York time. The bot token was kept as it is (your choice). Left: signing in to Claude
Code on the server, for the AI steps (see "Claude Code on the VPS" below), then
`python3 -m scripts.runner --enable-ai`.

## The server is shared

The runner keeps out of your other applications' way:
- it runs at low CPU priority;
- it is the first process the kernel stops if memory ever runs out;
- it can't use more than 512 MB (it normally peaks near 100 MB).

If memory runs short, the run fails and you get a Telegram error message, at most one a day. Heavy one-off jobs, like
backtests, belong on your Mac, not on the server.

## 1. Telegram (5 min)

1. If a bot token is ever pasted into a chat or a file, revoke it: in Telegram open **@BotFather** → `/mybots` →
   your bot → **API Token** → **Revoke current token**, then run step 4's `setup_secrets` again.
2. You type the token into the setup script in step 4 (hidden input), never anywhere else.

## 2. The `trader` user on the VPS (5 min, once)

Log in with your usual admin account and run (leave out `sudo` if you are root):

```bash
sudo adduser --disabled-password --gecos "" trader
sudo install -d -m 700 -o trader -g trader /home/trader/.ssh
sudo cp ~/.ssh/authorized_keys /home/trader/.ssh/authorized_keys   # the keys you already log in with
sudo chown trader:trader /home/trader/.ssh/authorized_keys
sudo chmod 600 /home/trader/.ssh/authorized_keys
```

`trader` gets no admin rights, so the system can't touch your other applications. Check from your Mac:

```bash
ssh trader@<vps> 'python3 --version; df -h ~ | tail -1; date -u; crontab -l 2>/dev/null; echo ok'
```

It needs Python 3.8 or newer and about 3 GB free. Send me that output.

## 3. Copy the code to the VPS (2 min)

On your Mac:

```bash
cd ~/workspace/trading/trading_agent
git bundle create /tmp/trading_agent.bundle build
scp /tmp/trading_agent.bundle trader@<vps>:
ssh trader@<vps> 'git clone -b build trading_agent.bundle trading_agent && cd trading_agent && python3 -m unittest discover -s tests 2>&1 | tail -1'
```

The last line must say `OK`.

## 4. Secrets and portfolios (5 min)

```bash
ssh trader@<vps>
cd trading_agent
python3 -m scripts.setup_secrets      # SEC User-Agent ("Your Name you@example.com"), then the Telegram token
python3 -m scripts.universe           # downloads the S&P 500 list (about 2 minutes)
python3 -m scripts.runner --init --budget-eur 3000
python3 -m scripts.runner --force evening --dry-run   # shows the first messages without sending them
```

The first dry run takes about 10 minutes: it downloads every company's SEC filings once. Later runs reuse them for a
day.

`setup_secrets` asks you to send any message to your bot, then sends a test message back. Secrets are stored in
`~/.config/trader/secrets.env`, readable only by `trader`.

## 5. Switch it on

```bash
crontab -e     # as trader, then paste the two lines from scripts/crontab.txt
```

From then on the server runs by itself every weekday. Telegram messages arrive only when something happens, plus a
summary every Friday evening. **No Friday message means something is wrong**: check `trader/logs/`.

## Claude Code on the VPS (optional, for changes and questions)

```bash
ssh trader@<vps>
curl -fsSL https://claude.ai/install.sh | bash   # Claude Code's official installer
cd trading_agent && claude                       # sign in with your claude.ai account
```

Or in VS Code: Remote-SSH → `trader@<vps>` → open `/home/trader/trading_agent`. `CLAUDE.md` and `PLAN.md` give that
session everything it needs.

## The dashboard

**https://trader.91-98-68-131.sslip.io**, no password (your choice: anyone with the address can view it; search
engines are asked not to index it). It shows four pages:
- the portfolios against the S&P 500, with a chart;
- positions with their stop levels;
- every signal with its result;
- the latest screen.

It is read-only. The prices and results are refreshed by each evening run, and new signals appear at once.

To add a password later: `python3 -m scripts.web --set-password` on the server (typed hidden), remove `--open` from
the `scripts.web` line with `crontab -e`, then `pkill -f "scripts.web --serve"` (cron restarts it within 5 minutes). Ten
wrong passwords from one address then lock that address out for 15 minutes. Cron keeps the server running. To switch
it off, remove the `scripts.web` line with `crontab -e` and run `pkill -f "scripts.web --serve"`. Caddy forwards the
address to it; a backup of the Caddy config from before is at `/etc/caddy/Caddyfile.before-trader-2026-11-27`.

## The ETF plan

A fourth paper portfolio, **ETF**, puts €3,000 into two index funds over 12 months and then holds them:

| Fund | ISIN | Share |
|---|---|---|
| iShares Core S&P 500 UCITS ETF (Acc) | IE00B5BMR087 | half |
| Vanguard FTSE All-World UCITS ETF (Acc) | IE00BK5BQT80 | half |

A message comes on the first evening of each month for a year, with the two amounts. In Trade Republic you can set it
up once as a savings plan (free, no €1 fee): search each ISIN, choose "Savings plan", the amount, monthly. After the 12th
instalment it just holds: no stop, no sell signals. Why this way and not dip-buying: `journal/backtests/etf-plan.md`.

## The AI's monthly self-review

On the first evening of each month, RULES+AI and AI PICKS each look back at their closed trades and vetoes (only when
there is something new) and send you up to three proposed lessons, numbered like `P-2027-01-1`. Nothing changes by
itself. To accept one, tell Claude in a session "approve P-2027-01-1": it adds the lesson to `prompts/lessons.md`,
logs it in `journal/decisions.md` and bumps `prompts/VERSION`, and the server gets it with the next update. To ignore
a proposal, do nothing. Past proposals are kept in `journal/lessons/`.

## Asking the bot

Send these to your bot in Telegram (it answers within 15 minutes, only you):

- `/report`: the scoreboard (each portfolio vs the S&P 500, win rate, result per trade)
- `/open`: open positions with their stop levels in dollars and euros
- `/last`: the last 10 signals and how they did
- `/signal S-0012`: one signal in detail (why, sell conditions, fill, result, sources)

## Routine

- **When a message arrives:** read it (about a minute). Nothing to place while it's paper.
- **Every Friday:** the scoreboard arrives on its own; on the first evening of a month, a CSV of every signal.
- **The AI steps** need Claude Code installed and signed in on the VPS (section above). Without it, the
  messages say "AI step not active", RULES+AI copies RULES and AI PICKS stays in cash.
- **Backup (weekly, from your Mac):** `scp -r trader@<vps>:trading_agent/journal ~/trading_agent_backup/`
- **To stop everything:** `crontab -r` as `trader` (positions and the track record stay on disk).

## Dates

| Date | What happens |
|---|---|
| first evening after step 5 | first build: about 10 picks each for RULES (silent) and RULES+AI |
| 10 Mar 2027 | first quarterly review with frozen rules |
| late Mar 2027 | decision on RULES with real money (only if the backtest and the paper run pass) |
| 20 May 2027 | earliest real-money start for RULES |
| ~Jun 2027 | earliest decision on the AI portfolios (at least 6 months of paper results) |
