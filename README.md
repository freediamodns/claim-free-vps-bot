# Claim Free VPS Bot

Separate Discord bot for a FreeVM membership-gated Ubuntu VPS claim. Supports both `/claim` and `>claim`; each Discord account can have one active claim.

## What claimants receive

- Ubuntu 24.04 container with 4 GiB memory and 2 CPU cores.
- Private terminal access through `/sshx` or `>sshx`.
- One active VPS per Discord account.
- A configurable pool ceiling (`MAX_ACTIVE_CLAIMS`, defaults to 20). Public self-service provisioning is not unlimited; a finite Docker host can run out of memory, CPU, disk, or inodes.
- `/release` or `>release` deletes the user's VPS and frees its claim slot.

## Isolation and limitations

Claimed containers use Docker bridge networking and are **not privileged**. No container ports are published on the host. This allows multiple VPS containers to use the same internal service port, but services are not directly reachable from the public internet. A claimant can use an outbound Cloudflare Tunnel from inside the container.

These are unprivileged Ubuntu containers, not virtual machines. They do not include systemd or Docker-in-Docker, and cannot run Pterodactyl Wings. Do not change `privileged=False` or expose the Docker socket to claimants; doing so would give untrusted users access to the bot host's Docker daemon.

## Setup

1. Create a **new Discord application and bot** for this project. Do not reuse the existing KTS bot token.
2. Invite the new bot to the FreeVM guild (`1559218178754879640`) and the server where claims will be made. Enable **Server Members Intent** and **Message Content Intent** in the Developer Portal. The bot needs permission to view the FreeVM guild and fetch members.
3. On the Linux Docker host, clone this repository and configure it:

   ```bash
   git clone https://github.com/freediamodns/claim-free-vps-bot.git
   cd claim-free-vps-bot
   cp .env.example .env
   nano .env
   ```

4. Set `DISCORD_TOKEN` to the new application's bot token. Keep `.env` private. Set `MAX_ACTIVE_CLAIMS` to a number your host can safely support; the default is 20. `FREEVM_GUILD_ID` is prefilled from the invite and can be changed if needed.
5. Install dependencies and start the bot:

   ```bash
   python3 -m venv .venv
   . .venv/bin/activate
   pip install -r requirements.txt
   python bot.py
   ```

The bot account needs access to the Docker daemon. On first claim, it builds the local Ubuntu image from `container/Dockerfile`. The bot syncs slash commands on startup; Discord may take a short time to show them.

## Commands

| Command | Description |
| --- | --- |
| `/claim` or `>claim` | Verify FreeVM membership and claim a 4 GiB / 2-core VPS. |
| `/sshx` or `>sshx` | DM a private terminal link for the caller's VPS. |
| `/release` or `>release` | Permanently delete the caller's VPS and free the claim slot. |

Claims are stored in `data/claims.json`. Back it up with the Docker host's container inventory. Never commit `.env` or claim data.
