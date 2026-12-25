# <img src="azure/static/azure-100.png" width="36" alt=""> Azure 100 Console

[简体中文](README.md) · **English**　|　[Install](#install) · [First sign-in](#first-sign-in) · [Create a VM](#create-a-vm) · [Billing and budget](#billing-and-budget) · [Telegram](#telegram-alerts) · [Upgrade](#upgrade) · [Backups](#backup-and-migration) · [Recovery](#account-recovery)

A self-hosted dashboard for managing Azure VMs across subscriptions. See which machines are running, find public IPs that still cost money, and estimate how long each Azure for Students credit balance will last.

**Already installed?** Run `az` on the server. Choose **3** for the sign-in link, **2** to upgrade, or **4** to configure HTTPS. If you use the Azure CLI or your shell can't find `az`, run `sudo /usr/local/sbin/az100`.

![Instances grouped by subscription, with public IPs and estimated costs](docs/images/fleet-en.png)

## Install

Use a Linux server with access to GitHub and package repositories. Sign in as root or a user with sudo access. **Run one of the commands below.** The installer handles dependencies.

### Automatic installation

Start here on Debian 12, Ubuntu, and other common distributions. The installer chooses a native service on systems with systemd and APT, DNF, Zypper, or Pacman. Elsewhere it tries Docker.

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh
```

### Docker installation

Use this command if you prefer a container. The installer uses your existing Docker engine or tries to install and start Docker from the system repositories. You get the same `az` menu.

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh docker
```

<details>
<summary>Install with wget or from a source archive</summary>

Automatic installation with wget

```bash
wget -O az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh
```

Docker installation with wget

```bash
wget -O az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh docker
```

For a full source archive, extract it and open the directory containing `setup.sh`. Run `sudo sh setup.sh local` for automatic installation or `sudo sh setup.sh local docker` for Docker. Dependencies still require an internet connection.

</details>

[Native deployment guide](deploy/README.md) · [Docker guide](deploy/containers.md) (in Chinese)

## First sign-in

### Which access option should I choose?

If you have a domain, point an unused subdomain at the server and allow inbound TCP ports 80 and 443. Choose **1** and enter just the hostname, such as `panel.example.org`.

| Your server | Access menu |
| --- | --- |
| Ports 80 and 443 are free | **1** sets up Caddy and automatic certificate renewal |
| Caddy or system Nginx already serves other sites | **1** checks whether it can reuse the proxy. Nginx can use an existing certificate or request one with Certbot. Setup stops if it cannot safely add the site |
| You already configured HTTPS for the console | **2** verifies your proxy. Forward to `http://127.0.0.1:7777` and preserve the Host header |
| Your domain isn't ready | **0** keeps the console local. Run `az` and choose **4** when ready |
| You temporarily need public IP access | **3** enables HTTP. First restrict TCP 7777 to your own IP |

> **Public HTTP exposes passwords and session cookies in transit.** A random URL cannot encrypt the connection. Enable HTTPS before connecting Azure. Once HTTPS is configured, the console listens on loopback and you can remove the public firewall rule for 7777.

### Where do I sign in?

When installation finishes, save the administrator name and temporary password. **The password appears only once.** Open the **full** sign-in URL, including the random path after the hostname. A 404 at the bare domain is expected. To see the URL again, run `az` and choose **3**.

1. Sign in with the temporary credentials. Replace **both** the username and password.
2. Register a passkey or authenticator app, or skip this step and return to account security in Settings later.
3. Once you register a passkey, it becomes the only sign-in method. Check that you can use it on your new device before switching. See [account recovery](#account-recovery) if you lose access.

## Create a VM

1. **Import a subscription.** Open Accounts and sign in to Azure. Enter the device code on Microsoft's page, approve the request, then return and check the subscription ID before importing. You can also add an existing service principal.
2. **Sync existing resources.** Open Instances and sync the subscription. Check the VMs, disks, and IPs already in use before planning another machine.
3. **Pick a region and size.** Open Create VPS and check quotas for the allowed regions. The size picker updates as you switch regions and reuses cached results. Refresh regional sizes and prices when you need newer data. Available quota doesn't guarantee capacity.
4. **Review the cost.** Choose a name, OS, disk, public IP, and ports. Compare the extra monthly cost with the new subscription total. Check the subscription and number of VMs before submitting.
5. **Follow the task log.** If a request times out or the console restarts, check the resource group for a VM, network interfaces, disks, and IPs before trying again. The console won't replay interrupted operations automatically.

Save common choices as a VM template. Templates omit credentials, port rules, and initialization scripts. Review the ports and current price each time you use one.

## Billing and budget

**Can I afford another VM?** Open **Costs → Budget**. **What did I pay yesterday?** Open **Costs → Actual bill**. Check the selected subscription in both views. The overview adds balances for convenience. Each subscription spends its own credit.

![Example budget with 80 USD left, 3.65 USD per month and 47.40 USD available until expiry](docs/images/planner-en.png)

In the Demo · Lab example above, the last balance check showed **80 USD** with **230 days** left.

| Question | Example | How to read it |
| --- | --- | --- |
| How much has Azure billed this month? | No data | No billing snapshot is available. Refresh the actual bill and check the last date covered |
| What would another month cost? | 3.65 USD | This example assumes compute and disk are covered. The public IPv4 address costs 0.005 USD per hour × 730 hours |
| What if I keep it until the credit expires? | 27.60 USD | 230 days × 24 hours × 0.005 USD |
| What's left for a second VM or AI API calls? | **47.40 USD total** | 80 − 27.60 − a 5 USD safety reserve. This covers all 230 remaining days |

Prices here illustrate the calculation. Billing data can arrive late. **Seeing only IP charges doesn't establish free compute or disk eligibility.** A budget reserve won't stop Azure from charging for usage.

### Make the estimate more useful

1. Sync your credit balance in Budget. If Azure doesn't return one, check the portal and enter the remaining credit and expiry date manually.
2. Check Azure's free usage page separately. Accept the suggested free benefit end date only if it matches the portal. Otherwise edit the date. This changes the estimate in the console.
3. Expand the monthly compute allowance section and enter the hours already used for each size. VMs of the same size share that allowance. Check again at the start of each month.
4. Reserve a monthly amount for AI or traffic as needed. If your bill runs higher than expected, compare currencies, dates, and recent changes, then check for idle IPs, unattached disks, and other services.

## Manage instances

| Goal | What to do |
| --- | --- |
| Find a machine | Search by subscription, VM name, IP, or region. Add notes, pin frequent subscriptions, or collapse the others |
| See changes made in the portal | Sync the subscription. Opening Instances reads cached data. Manual sync normally has a 60-second cooldown. Adjust cache lifetimes in Settings |
| Start or stop a group | Select up to 10 VMs in one subscription. Check the resource groups and VM names before confirming |
| Pause compute charges | Stop and deallocate the VM. Check retained disks and IPs for ongoing charges |
| Replace a public IPv4 address | Existing connections will drop. Copy the new IP, update DNS and allowlists, then reconnect. Wait five minutes between changes on the same VM |
| Remove unused resources | Review the resource group inventory first. Deleting a group affects every service in it |

Subscription notes, pins, collapsed sections, VM templates, and monthly hours entered by hand stay in the current browser.

## Security

The Security Center in Settings shows recent verification failures, interrupted tasks, and signed-in devices.

- **Standard** allows a recent passkey confirmation to cover another single B1s, B2ats_v2, or B2pts_v2 VM with a disk up to 64 GB. For ten minutes you can change the name while keeping the session, source IP, subscription, and configuration the same. Deletion, backup, restore, and security changes require separate confirmation.
- **Strict** requires verification for every deployment, power action, and network change.
- **Read-only** blocks new cloud writes. From the server, use `az` → **5 → 6** to freeze writes or **5 → 7** to return to Standard. Check the task log for operations already submitted.

[Running the write service separately](docs/executor-isolation.md) is experimental and requires manual setup.

## Telegram alerts

1. Create a bot with @BotFather. Open a private chat with your bot and send `/start`.
2. Open Telegram in the console over HTTPS. Enter the bot token and numeric chat ID. Choose sign-in, task, balance, or daily summary notifications.
3. Request a pairing code and verify your administrator identity. Enter the six-digit code from the bot within three minutes.

The bot only sends notifications. Sign-in alerts include the source IP. Daily summaries use the console time zone and saved data without extra Azure polling. Pair the bot again after migration.

## Upgrade

Wait for active tasks to finish and [download a backup](#backup-and-migration). On either deployment, run `az`, choose **2** to review changes, then **1** to confirm. You can also open the upgrade screen directly.

```bash
sudo /usr/local/sbin/az100 2
```

Expect a brief interruption. If startup fails, the installer tries to restore the previous application or container. Database changes remain in place.

<details>
<summary>Does an older menu ask for a repository and commit hash?</summary>

Exit the old menu. This command detects the installed deployment and starts the upgrade immediately.

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh upgrade
```

</details>

## Backup and migration

**Keep the old console until you've restored and checked the new one.** Use the web interface on both servers.

1. In Settings, open Backup and restore. Enter a separate backup password twice.
2. With a passkey, click the encrypted download button and approve the prompt on your device. Otherwise enter the current administrator password and any required authenticator code before downloading.
3. Save the RAR file on your computer. The server keeps no copy of new downloads. The file contains Azure credentials. Store the password separately. **A lost backup password cannot be recovered.**
4. Install the new console and complete first sign-in. Leave the subscription list empty. Open Restore, select the original RAR without extracting it, enter the backup password, and preview the contents.
5. Check the subscription and plan counts. Confirm within five minutes using the **new console's administrator account**. Sync instances and sign in to Microsoft again if authorization has expired.

| What happens | Data |
| --- | --- |
| Imported from the backup | Subscriptions, Azure credentials, balances, budgets, time zone, and cache lifetimes |
| Kept on the destination | Administrator credentials, passkey, authenticator, sign-in URL, domain, certificates, and master key |
| Excluded | VM passwords, default scripts, Telegram pairing, browser preferences, task and sign-in logs, and cached snapshots |

Restoring the console leaves your Azure resources in place. [Migration checklist in Chinese](deploy/README.md#从-vps-a-迁移到-vps-b)

## Account recovery

| Problem | On the server |
| --- | --- |
| Lost URL or 404 | Run `az` → **3** and copy the entire address |
| Lost password or passkey | Choose **7** and type **Y**. This generates a temporary password, clears sign-in restrictions and verification methods, and ends all sessions |
| Locked out | Five failures from one IP in five minutes trigger a 999-minute IP lock. Choose **5** to check or lift it. Account limits apply separately |
| Interrupted setup before seeing credentials | If installation finished, configure access with **4**. Follow the prompt to regenerate the initial password if offered, or reset with **7** |

## Common questions

**Why does my shell say “command not found” when I type a number?** Run `az` first and wait for the menu. If the Azure CLI already uses that name, run `sudo /usr/local/sbin/az100`.

**What do the menu numbers mean?** Press **0** to go back or exit the main menu.

| Key | Action | Key | Action |
| --- | --- | --- | --- |
| 1 | Check service status | 2 | Check for updates and upgrade |
| 3 | Show sign-in URL and username | 4 | Configure HTTPS or public HTTP |
| 5 | Review sign-ins, unlock IPs, change URL | 6 | Restart the console |
| 7 | Reset password and clear verification methods | 8 | Uninstall and erase local data |

**Will uninstalling stop charges?** Option **8** defaults to cancel. Type **Y** to remove the local console and its data. VMs, disks, and IPs remain in Azure. Review them separately to stop ongoing charges.

**What should I include in a bug report?** Share the deployment type, version, steps, and error ID. Redact sign-in URLs, subscription IDs, IPs, passwords, tokens, and QR codes from screenshots.

---

Screenshots use demo data. Azure 100 Console is an independent community project unaffiliated with Microsoft.
