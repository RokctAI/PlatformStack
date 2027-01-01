# The server is lost: bring everything back

For somebody who has never done it. Everything is done in a browser: at the hosting company, on GitHub and where our domains'
DNS is kept. By our own guess steps 1 to 4 take an hour or two, and step 5 about half an hour more.

Is the old server still there, and only too old or too small? Then take [MOVE.md](MOVE.md): nothing is lost that way.

**Never type a password into a chat, a pull request or this page.** Every setting that is needed already stands in one file,
`.env/production.env` of the private repo Occultation. This page only gives their names.

## What comes back, and what doesn't

| Back, as in the last copy | Lost |
|---|---|
| The hub's database: businesses, people, customers, books, plans, wallets | Everything after the last copy. It is made every night at 01:30 (Johannesburg), so up to a day |
| The Sticks: chats, memory, routines, files, and the key that opens the chats | Sign-ins on the websites: everybody signs in there once more |
| Connected apps, and people's passwords | Mail that waited on the server, and the server's logs |
| The hub's files. Old photos and files in cold storage open again too: the copy holds what opens them, and the bucket's settings (`COLD_...`) stand in production.env | |
| The mailboxes and the mail server's signing keys, in copies from January 2027 on | |

The copies are in the private repo platform-backups, one folder a day, locked. The password that opens them is `BACKUP_PASSPHRASE`.

The hub, the engine and the websites themselves are built from our repos. Certificates and the inner passwords make themselves again.

## The steps

**1. Rent a new server.** Ubuntu 24.04, empty, at least 8 GB of memory and 100 GB of disk, with a fixed IPv4 address. It must offer
KVM ("nested virtualization"; a file `/dev/kvm`): without it the Sticks' engine doesn't start. Step 4 checks that. Choose sign-in as
root or as a user that may do everything (`sudo`) with a password. Keep the page with its address and password open.

**2. Write the new server into the settings.** On GitHub open Occultation, `.env/production.env`, the pencil:
- the address: the first line that begins with `MASTER_VPS_HOST`, `CONTROL_VPS_IP`, `VPS_HOST` or `VPS_IP`
- the login: `MASTER_VPS_USER` and `MASTER_VPS_PASSWORD`
- leave `MASTER_VPS_DEPLOY_KEY_B64` and everything else as it is. Where an admin key is set (`MASTER_VPS_SSH_KEY_B64`, or
  `MASTER_VPS_SSH_KEY` here or in PlatformStack's secrets), it is used in place of the password: empty it, or put it on the new server.

Save it on the main branch.

**3. Point our names to the new server.** Where the DNS of our domains is kept, look in every domain for records that hold the old
server's address, and put the new one there:
- type A: the websites in `platform/sites/routes/routes.list`, the hub (`platform.` and `*.` of the domain in `TENANT_DOMAIN`), the
  star record of cortexagency.co, and the mail names (`mail.`...)
- type AAAA: the new server's IPv6 address, or delete the record if it has none
- type TXT that begins with `v=spf1`: the old address after `ip4:` and `ip6:`, in every domain that sends mail

Do it before step 5: without it there are no certificates, and nobody finds the new server.

**4. Put the copy back.** PlatformStack, **Actions, "Bring the server back"**, Run workflow:
- first `look`. It signs in, installs Docker and says whether the server is new, which copies there are, and whether our password
  opens the newest. It puts nothing back.
- then `put-back`. It ends with "DONE". If it was cut off, run it again: it starts over.

If it says that a copy is damaged, give an earlier day.

**5. Start everything.** PlatformStack, **Actions, "Build (Smart)"**, Run workflow, on main. It builds the newest main, puts it on the
server and starts hub, engine, websites and mail. An ordinary update took 32 minutes on 27 December 2026.
**Never before step 4**: the hub would start empty. If that happened, let the hosting company reinstall the server and begin at step 4.

**6. Look at it**, a quarter of an hour later, when the certificates are there:
- **Actions, "Sign-in check"** and **Actions, "Hub check"**: both green. In step 5 the sign-in check can still be red, because a
  certificate was not there yet.
- Sign in yourself in the Sticks app, open a chat with old messages, and open usesticks.com.

**7. Mail.**
- Only when step 4 said that the copy has no signing keys: **Actions, "Mail check"**, `dkim`: it prints one TXT record for each domain. Put each in that domain's DNS in place of the old one.
- At the hosting company set the server's name for its address ("reverse DNS") to the name in `SMTP_SERVER`, and ask them to open
  port 25 to the outside if it is closed. Until then our mail lands in spam or doesn't arrive.
- **Actions, "Mail check"**, `diag`, says whether mail goes out.

**8. After it.**
- Look at PayFast for payments of the hours that are lost, and put them right by hand.
- What a Stick did in those hours it may do again, a reminder that was already sent for example.
- The next night the new server makes its first copy. **Actions, "Nightly backup"**, `look`, says so the morning after.
- Only for customers' own domains and for servers rented for customers: the server agent has to be told about the new server, by
  somebody who can work on a server: `platform/scripts/enrol_server_agent.sh`.

## What was tried, and what was not

Tried on 27 December 2026 (agent queue item 681), on a throwaway computer with made-up data and a made-up password: a server like
ours (the hub and the engine from our own code, moved to one site for every business, two businesses, a locked chat, files), copied by our own
nightly backup, lost, and brought back with steps 4 and 5. All of its tables came back with the same number of rows, the customer
signed in and read the old chat. Putting it back took 10 seconds and the update 2 minutes, with very little data and with everything built
already. Also tried: a wrong password, a damaged copy, another address in the settings, being cut off halfway, and a server that has a hub.

Only read, not tried: a rented server and its login, the DNS, the certificates, the mail server, the websites and a real copy.
Every Sunday the server itself opens its newest copy as a test (`restore_test.sh`).

How it works inside: `bring_back.sh`, beside this file, and `platform/scripts/tests/test_bring_back.py`.
