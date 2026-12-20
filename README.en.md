# <img src="azure/static/azure-100.png" width="38" align="absmiddle" alt=""> Azure 100 Console

[简体中文](README.md) · **English** · [Container operations](deploy/containers.md) · [FAQ](#faq)

A self-hosted dashboard for Azure subscriptions. Manage VMs, public IPs and disks, check charges against your bill, and plan how long each student credit balance will last.

## Install on Linux

Connect to your server over SSH as root or a user with sudo access. Run **one** command. The installer handles system packages and application dependencies.

### Default installation · curl

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh
```

**Or use wget**

```bash
wget -O az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh
```

Hosts running systemd with APT, DNF, Zypper or Pacman default to a native service. Other hosts default to Docker.

### Docker installation

To use Docker explicitly, run only the command below. Choose one deployment per host because both share the management menu and port.

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh docker
```

The installer reuses a running local Docker Engine. If it is missing, the script attempts to install and start it using your configured repositories. The dashboard and Caddy run in separate containers with the same `az` menu as native installs. See [wget, migration and container operations](deploy/containers.md).

Review the [bootstrap script](setup.sh). For HTTPS point your domain to the VPS and open TCP ports 80 and 443.

### First sign-in

1. **Choose access.** In setup or `az → 5`, select **1** for automatic Caddy HTTPS, **2** for your own proxy or **3** for public HTTP. Choose 0 to leave access unchanged. Automatic mode can reuse a standard systemd Caddy service with `/etc/caddy/Caddyfile`. It backs up, validates and reloads the configuration. For manual mode, first proxy your domain to `127.0.0.1:7777`, preserve Host and overwrite forwarded protocol and IP headers.
2. **Save the URL.** Use `az → 3` to display it. HTTP exposes passwords and session cookies. Restrict TCP 7777 to your IP before enabling HTTP. HTTPS binds the panel to loopback. Remove any unused cloud firewall rules. An upgrade preserves existing access settings.
3. **Change both credentials.** First sign-in requires a new username and password. After configuring a fixed HTTPS domain, add a passkey or an authenticator in account security. Switch languages in the top right.

## Using the console

### Connect a subscription

Open **Accounts** and sign in with a Microsoft device code or add a service principal. Check the subscription ID before naming each account, especially when several share the same display name.

In **Instances**, sync the subscription once. The page prefers cached data. After changing resources in the Azure portal, refresh just the affected subscription.

![Demo showing separate balances, VM details and IP addresses for two subscriptions](docs/images/fleet-en.png)

| Goal | Action | Before you proceed |
| --- | --- | --- |
| Create a VM | In Deploy, pick a subscription, region and size, then review the estimate | Available quota does not guarantee regional capacity |
| Pause compute charges | Choose Deallocate under Instances | Disks and public IPs can still incur charges |
| Replace an IPv4 address | Select Change IPv4 | Expect active connections to drop. Update DNS and allowlists |
| Clean up unused resources | Review individual IPs and disks in the inventory | Deleting a group removes all its resources, including unlisted services |

### Check costs and plan spending

In **Costs**, select a subscription and check the balance, credit expiry and free service expiry separately. Each subscription spends its own credit.

![The budget view shows an estimate while waiting for the first Azure bill](docs/images/planner-en.png)

The example above shows **$3.65 per month** for current resources while the bill still says **No data**. Azure Cost Management can take time to report charges. The monthly estimate uses the inventory, reference prices and your benefit settings. An IP-only bill cannot establish eligibility for free compute or storage.

Both screenshots use fictional data. Reserving a budget for a second VM or AI APIs helps with planning but does not enforce a spending cap.

## Maintenance

Reconnect over SSH and type `az`, or run `sudo /usr/local/sbin/az100` in the current session. Commands with arguments such as `az login` still go to Azure CLI.

| Key | Action | Key | Action |
| --- | --- | --- | --- |
| 1 | Service check | 5 | HTTPS and public access |
| 2 | Update panel | 6 | Login history, IP locks and entry rotation |
| 3 | Show private URL | 7 | Restart |
| 4 | Reset admin password and factors | 8 | Uninstall and remove local data |

### Update the panel

Run `az`, choose **2** to review the latest release, then **1** to update or **0** to cancel. The service stays online if already current. Wait for pending tasks before updating.

If your old menu asks for a repository and commit SHA, run this once on the server. It detects native and Docker deployments and keeps your accounts, private URL and subscriptions.

```bash
curl -fsSLo az100-setup.sh https://raw.githubusercontent.com/shinkumiyo/azure-100-console/main/setup.sh && sh az100-setup.sh upgrade
```

### Download a backup

Use Settings in the browser to download an encrypted RAR to your device. No new copy is kept on the server. Updates do not create backups. Rolling back the program will not undo database changes.

## FAQ

**Why does the domain return 404?**

The root path intentionally hides the login page. Use option 3 to retrieve the full URL. Never post the private path or sign-in screenshots in public issues.

**Forgot your password or locked out?**

Use option 4 to reset admin credentials or option 6 to unlock an IP. Five failures from one IP in five minutes lock it for 999 minutes.

**What moves to a new server?**

Download the encrypted RAR in Settings and keep the backup password separately. Complete the first sign-in on the new panel, upload the archive, preview and confirm. The destination must have no subscriptions, plans or tasks. The backup includes Azure credentials, balances, plans, time zone and cache settings. The destination keeps its administrator, password, factors, private URL, domain and certificates.

**Will uninstalling stop Azure charges?**

No. Uninstalling removes the local panel. Check the Azure portal for resources that are still running or billable.

---

Azure 100 Console is an independent community project, unaffiliated with Microsoft.
