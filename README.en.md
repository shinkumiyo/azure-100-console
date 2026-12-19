# <img src="azure/static/azure-100.png" width="38" align="absmiddle" alt=""> Azure 100 Console

[简体中文](README.md) · **English** · [Detailed Debian guide (Chinese)](deploy/README.md)

A self-hosted dashboard for running Azure VMs on a student budget.

If you stop a VM today, what will you still pay for tomorrow? Check whether Azure has deallocated the machine, which disks remain, and whether you're keeping a public IP. The console groups those resources by subscription so you can see what a change will affect before you make it.

![Two demo subscriptions with separate balances, VM details and monthly estimates](docs/images/fleet-en.png)

## Start with one subscription

1. In **Accounts**, sign in with a Microsoft device code or add a service principal. Check the subscription ID, especially if several accounts share the same display name.
2. Open **Instances** and sync once. The page uses cached data on subsequent visits. If you change something in the Azure portal, refresh that subscription.
3. Check your remaining credit against the portal. Enter the credit expiry and free service expiry separately. The total at the top is for reference. Each subscription spends its own credit.
4. In **Deploy**, compare regions, VM sizes, disks and networking before creating a VM. Available quota does not guarantee regional capacity.

## Reading the budget

| Number | What it tells you |
| --- | --- |
| Billed this month | Charges reported by Azure Cost Management. No data means the bill isn't available yet. It does not mean zero spend. |
| Monthly estimate | The cost of keeping today's resources, given reference prices and your free service settings. An IP-only bill cannot establish future eligibility for free compute or storage. |
| Additional budget until expiry | What you can allocate to another VM, traffic or AI APIs after expected costs and reserves. This estimate does not enforce a spending limit. |

![The budget view keeps projected costs separate from an unavailable bill](docs/images/planner-en.png)

Both screenshots use an isolated demo database with fictional accounts, addresses and balances. In this example, the first bill hasn't arrived yet, but the console can already estimate the monthly cost.

## Install on Debian 12

Use a server with systemd. For automatic HTTPS, point a domain at the server and allow inbound TCP ports 80 and 443. Keep port 7777 private. The backend listens on loopback.

```bash
sudo apt-get update
sudo apt-get install -y git ca-certificates
git clone https://github.com/shinkumiyo/azure-100-console.git
cd azure-100-console
git rev-parse HEAD
less install.sh
sudo bash install.sh 1
```

Review the checkout before running the installer as root. Follow the Caddy prompts and save the **full private URL, temporary username and password** printed in the terminal. A 404 at the domain root is intentional. Change both credentials on first sign-in, then set up a passkey or an authenticator in account security. Use the language switch in the top right.

Without a domain, run `ssh -N -L 127.0.0.1:7777:127.0.0.1:7777 user@server` on your computer, substituting your SSH account and host. Keep the tunnel open and use the complete local URL from the installer. Never expose the HTTP listener directly.

### Day-to-day operations

Reconnect over SSH and type `az`, or run `sudo /usr/local/sbin/az100` in the current session. Commands with arguments such as `az login` still go to Azure CLI.

| Key | Action | Key | Action |
| --- | --- | --- | --- |
| 1 | Install | 5 | Configure Caddy HTTPS |
| 2 | Back up and upgrade | 6 | Check status or unlock an IP |
| 3 | Show private URL | 7 | Restart |
| 4 | Reset admin password and factors | 8 | Uninstall and remove local data |

Five failed sign-ins from one IP in five minutes lock that IP for 999 minutes. Before upgrading, wait for pending tasks, save a backup, then run `sudo bash install.sh 2` from a reviewed new checkout. The installer also saves a local snapshot under `/var/backups/azure-manager/`.

### Moving to another server

Download the encrypted RAR under **Settings**. Store its password separately. Complete first sign-in on the destination, upload the archive without extracting it, preview the contents and confirm. The destination must have no subscriptions, plans or task records.

- The archive contains Azure credentials, subscriptions, credit balances, plans, time zone and cache settings. Treat it like a key.
- The destination keeps its admin credentials, factors, private URL, domain and certificates. The VMs stay in Azure.
- Deleting a resource group removes everything in it, including services the dashboard doesn't list. To pause compute, deallocate the VM. Uninstalling the console leaves Azure resources running and potentially billable.

## Run the tests

Use a clean Python 3.11 virtual environment. On Windows, substitute `requirements-windows.txt`.

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests
```

For bug reports, include the revision, steps and error reference. Keep private URLs, subscription IDs, IPs, raw logs, tokens and backups out of public issues. Report security concerns privately.

Derived from [elunez/azure-manager](https://github.com/elunez/azure-manager), originally [1injex/azure-manager](https://github.com/1injex/azure-manager). An independent community project, unaffiliated with Microsoft.
