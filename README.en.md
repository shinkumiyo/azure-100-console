# <img src="azure/static/azure-100.png" width="38" align="absmiddle" alt=""> Azure 100 Console

[简体中文](README.md) · **English** · [Install](#install) · [Create your first VM](#create-your-first-vm) · [FAQ](#faq)

Azure 100 Console is a self-hosted dashboard for managing multiple Azure subscriptions. See which VMs are running, what disks and public IPs they use, and how much a new VM might add to your monthly bill.

If your Azure for Students credit keeps dropping while your VM is within its free allowance, start with the subscription’s resource list. A static public IP or a disk you kept after shutting down a VM can still cost money.

![Two example subscriptions with VM status, public IPs and cost estimates](docs/images/fleet-en.png)

## Install

Connect to a Linux server as root or a user with sudo access. **Choose either native or Docker.** The installer checks for missing dependencies and installs them.

### Native

Recommended for Debian, Ubuntu and other Linux systems running systemd. Run this in your server terminal.

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh
```

<details>
<summary>Use wget instead</summary>

```bash
wget -O az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh
```

</details>

The default installer supports APT, DNF, Zypper and Pacman on systemd hosts. It tries Docker on other systems. [Native deployment guide in Chinese](deploy/README.md)

### Docker

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh docker
```

The installer uses your existing Docker Engine or tries to install and start one from your system repositories. Both deployments use the same management menu. [Docker guide](deploy/containers.md)

## Open the dashboard

Choose how you want to connect first. When deployment finishes, the terminal shows the access details, **admin username and temporary password** together. Save the password now. It appears only once.

| Your setup | Choose | Next step |
| --- | --- | --- |
| A domain ready for HTTPS | **1** Automatic setup | Point the domain to the server and open TCP 80 and 443. A dedicated Caddy is installed only when both ports are free and no proxy is detected |
| System Nginx | **1** Reuse Nginx | Enter an unused hostname. Use its existing Let's Encrypt certificate or confirm Certbot issuance and renewal. For an existing proxy rule, choose **2** |
| Caddy already hosts other sites | **1** Reuse Caddy | Enter an unused hostname. Custom host Caddyfile paths are supported. The installer verifies ownership, backs up the file and reloads Caddy gracefully |
| Nginx or a custom proxy | **2** Manual proxy | Set up HTTPS on the same host, forward requests to `127.0.0.1:7777`, then enter the hostname in the menu |
| No domain yet | **3** Public HTTP | Restrict TCP 7777 to your IP before you confirm. Open the full URL printed in the terminal |

> **HTTP exposes passwords and session cookies in transit.** Set up HTTPS before connecting an Azure subscription. Once HTTPS works, the dashboard listens on loopback only. Remove any inbound rules you added for port 7777.

If you skipped setup, type `az` and choose **4**. If the current shell already uses Azure CLI or cannot find `az`, run `sudo /usr/local/sbin/az100` (omit sudo as root). Enter the numbers at the menu prompt.

Choose **0** to postpone setup and see the temporary password once. **Ctrl+C** cancels the access wizard without displaying it. The panel is already installed. Choose **7** to reset the password, then **4** to configure access.

Choose **3** to see the entry URL and administrator username. Copy the entire URL, including its random path, into your browser. Use the temporary password shown at the end of installation. If you upgraded before completing first sign-in, the HTTPS wizard offers to issue a new temporary password. Accepting invalidates the previous one.

1. **Admin account.** Change both the initial username and password. The old credentials stop working when you select **Save and continue**.
2. **Sign-in protection.** Register a passkey or scan the QR code with an authenticator and confirm the code. You can also choose **Skip and open console**. If HTTPS is not configured yet, skip this step and return to Settings → Account security after enabling HTTPS.

**Registering a passkey disables password sign-in.** Check that you can use your passkey before changing devices. If you lose your device, run `az` on the VPS, choose **7** and confirm with **Y**. This resets the password, removes enrolled factors and signs out all sessions.

## Create your first VM

When you submit, confirm with your admin password, your authenticator code or your passkey, depending on how you sign in. Cancelling creates no VMs and does not count as a failed sign-in.

Under **Settings → Security Center**, strict mode also requires confirmation for power and network changes. Read-only mode pauses new cloud changes. Tasks already submitted continue to run. On the VPS, use `az` and select **5 → 6** to freeze writes or **5 → 7** to return to standard mode.

1. **Connect a subscription.** In account management, sign in using the Microsoft device code flow. If several subscriptions share a name, check the subscription IDs and give each one a distinct label.
2. **Sync existing resources.** In the fleet view, sync the subscription you just added. The console normally reads cached data. After a change in the Azure portal, refresh only the affected subscription.
3. **Pick a region and VM size.** Open Create VPS and check quotas across allowed regions. The size picker updates automatically and reuses the results when you switch regions. Sync regional sizes and prices manually for a fresh check. Available quota does not guarantee Azure capacity.
4. **Review the estimate.** Check the subscription, VM count, OS disk, public IP and additional monthly cost before submitting. Follow the task log for progress. If deployment fails, inspect the resource group before removing anything.

### What the numbers mean

![Example budget showing estimated monthly costs while the Azure bill is pending](docs/images/planner-en.png)

The example shows **$3.65** in estimated monthly costs while the bill is still pending. The two views answer different questions.

- **What has Azure charged so far?** The billing view uses Azure Cost Management data, which can lag behind usage. An IP charge alone does not confirm that compute and disks are free.
- **How long might my credit last?** The planner uses the current resource list and estimated prices. Check your remaining credit in the portal and enter separate expiry dates for credit and free benefits. Each subscription has its own balance.

You can model another VM or reserve room for AI API usage. A planning reserve does not cap Azure spending. All screenshots use sample data.

## Working with multiple subscriptions

Use notes, pins and collapsible cards to organize subscriptions. Opening Instances reads local snapshots. Sync one subscription or refresh visible cards in sequence. You can start or deallocate up to ten eligible VMs from one subscription at a time. Check the list before confirming. Disks and reserved IP addresses may continue to incur charges.

Deployment presets save the region, size, image, disk and public network options. Presets, notes and month-to-date hours stay in this browser. Check usage in Azure before entering hours. A zero bill alone cannot establish eligibility.

In standard mode, a passkey verification for one B1s, B2ats_v2 or B2pts_v2 VM with a disk up to 64 GB covers repeat deployments under new names for ten minutes in the same session, from the same IP, with the same subscription and configuration. Each request still gets a single-use grant. Strict mode requires verification each time. Deletions, backups and security settings always require separate verification.

## Telegram alerts

1. Create a bot with @BotFather. Send `/start` to the bot.
2. Open **Telegram** in the panel over HTTPS. Enter the bot token and numeric chat ID and select events.
3. Send a binding code and verify your administrator identity. Enter the six-digit code delivered to your chat within three minutes.

The bot sends alerts only. Sign-in alerts include the source IP, so use a private chat. Daily summaries and budget reminders use saved plans and your panel time zone. They start after the service receives a request and do not poll Azure. Disconnecting deletes the stored destination. Bind again after migration.

## Maintenance

| Task | Where to go |
| --- | --- |
| Check service health or restart | `az` → **1** to check, **6** to restart |
| Upgrade | `az` → **2** to review, **1** to proceed. Wait for running tasks to finish first |
| Find your URL or reset access | **3** shows the URL. **7** resets the password and removes sign-in factors |
| Change HTTPS or public access | **4** |
| Review sign-ins, unblock IPs or rotate the entry URL | **5** |
| Back up or migrate | Download an encrypted RAR from the backup page in Settings. Upload and preview it on the new server |
| Uninstall | **8**. Press Enter to cancel or type **Y** to remove the local installation and data |

Choose **0** to go back or exit the main menu. Commands with arguments such as `az login` still go to Azure CLI.

If an upgrade fails, the installer attempts to restore the previous program or container. Database changes are not automatically reversed. After a restart, the next signed-in visit triggers read-only checks for interrupted tasks recorded by this version. Check the task log before retrying. Independent writer credentials require [manual executor setup](docs/executor-isolation.md).

## FAQ

**Why does my domain return 404?**

The root URL hides the sign-in page. Use menu **3** to get the complete URL. Redact the entry path, passwords, tokens and subscription IDs before sharing screenshots.

**Why do I still see charges after stopping a VM?**

Check that Azure has finished deallocating it. Retained disks and static IPs may still incur charges. Review every resource before deleting a group, including services outside the dashboard.

**Will changing IPv4 interrupt my connection?**

Yes. Be ready to update DNS records and IP allowlists. Check the new address after the task completes, then reconnect.

**How do I unlock my IP?**

Five failed attempts from one IP in five minutes trigger a 999-minute lock. Menu **5** shows the time left and lets you unblock the address. Account-level limits are separate.

**What moves to a new server?**

The archive carries Azure credentials and planning data. Your new server keeps its own administrator, password, sign-in factors, entry URL and certificates.

1. Open Settings → Backup and restore. Enter a separate backup password twice. Losing this password makes the archive unrecoverable.
2. Click Download encrypted backup and confirm with your passkey. Without a passkey, enter your admin password and an authenticator code if enabled before downloading. Check that the RAR file is on your device. The server keeps no copy.
3. Complete first sign-in on the new panel and leave it empty. Upload the original RAR, enter the backup password and preview the contents. Confirm with the new panel’s administrator credentials. Sync your instances and check the results before uninstalling the previous panel.

**Does uninstalling stop Azure charges?**

No. The uninstaller removes local software and data. Review and remove any unwanted cloud resources separately in Azure.

---

Azure 100 Console is an independent community project and is not affiliated with Microsoft.
