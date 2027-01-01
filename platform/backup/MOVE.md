# Move the platform to a fresh server

For somebody who has never done it. Use it when the server's own system is getting too old: **Actions, "Move the server"**, `look`,
says for how many more months it still gets security fixes. Also when another hosting company or a bigger server is wanted.

Nothing is lost on the way: the old server is stopped first, makes one last copy and opens it again to be sure. Only then does the
new one get it. By our own guess the platform stands still for an hour to an hour and a half. Websites, the app, Sticks and mail don't
answer in that time. Mail that others send us meanwhile comes later: their servers try again for days.

**Never let two servers run at the same time.** Both would answer people, send the same reminders and charge the same plans. The steps
below see to that, as long as their order is kept.

## Two ways

| | A new server beside the old one | The same server, made empty and filled again |
|---|---|---|
| Way back | The old server stands there, whole, and is woken up | A snapshot at the hosting company, made before, if it offers one |
| The DNS of our domains | The new address goes into every domain | Nothing to change |
| Our mail | The new address is unknown to other mail servers at first | Nothing changes for them |
| Cost | Two servers for some weeks | Nothing, or the price of a snapshot |

Choose Ubuntu 24.04 as the system. It gets security fixes until May 2029, and everything here was tried on it.

## The day before

1. **Actions, "Move the server"**, Run workflow, `look`. It has to end with "it could rest and make its last copy: yes".
2. **Actions, "Hub check"**: the nightly copy went well, and a copy was opened again to test it.
3. Only for a new server beside the old one: rent it (step 1 of [BRING-BACK.md](BRING-BACK.md)), and where the DNS is kept, set the time
   that others may remember our addresses ("TTL") to 5 minutes.
4. Tell the people who use the platform when it will stand still. Choose an hour when nobody works.

## The steps

**1. Put the old server to rest.** **Actions, "Move the server"**, `rest`, with the words `rest` and today's date, like
`rest 2027-01-31`. It is today's date in Greenwich: between midnight and two at night in South Africa that is still yesterday.
It ends with "DONE", and says how many mails could not go out yet. Those stay behind on the old server: if there are many, wake it
and look at the mail first. If it was cut off or something failed, run it again.

**2. Only for the same server:** at the hosting company make a snapshot, if it offers one. Then have the server reinstalled, empty, with
Ubuntu 24.04. **Never before step 1 ended with "DONE".**

**3. Steps 2 to 6 of [BRING-BACK.md](BRING-BACK.md)**: the new login into the settings, the address into the DNS (not for the same
server), put the copy back, start everything, look at it. In step 4 the newest copy has today's date.

**4. Mail.** The signing keys and the mailboxes come along, so the DNS records for the keys stay as they are. For a new address do the
two things at the hosting company in step 7 of BRING-BACK.md. **Actions, "Mail check"**, `diag`, says whether mail goes out.

**5. Afterwards.** Look at PayFast for payments of the hour in which we stood still. Keep the old server, at rest, for two weeks. Then
give it up at the hosting company, and choose there that its disk is wiped.

## The way back

Before step 3, or when the new server doesn't work:
- The old server beside the new one: put its address and login back into the settings and into the DNS. If the new one runs already, first
  switch it off at the hosting company. Then **Actions, "Move the server"**, `wake`, with the words
  `wake 2027-01-31, the new server is off` (today's date). What people did on the new server until then is lost.
- The same server: put the snapshot back at the hosting company, then `wake` as above. Without a snapshot there is only the copy: reinstall
  once more and begin at step 3.

## What was tried, and what was not

Tried on 1 January 2027, on a throwaway computer with made-up data: putting a server to rest, its last copy, a fault halfway and a second
try, putting that copy back on an empty server with the mailboxes and the signing keys, and waking the old one.

Only read, not tried: a rented server, the DNS, the hosting company's snapshot, and the whole way with our real data.

How it works inside: `rest.sh` beside this file, and `platform/scripts/tests/test_rest.py`.
