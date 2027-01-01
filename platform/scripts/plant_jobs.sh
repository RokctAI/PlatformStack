#!/usr/bin/env bash
# Puts the maintenance jobs of the platform owner's own water plant on his list in the app, Tasks, Mine (plant-jobs.yml; Ray
# 2026-12-28: "put it in server for me", then "nothing in mine"). Six jobs, with their steps, timers, limits and repeats.
# Runs as root on the Master VPS, inside the hub's container, with the hub's own code. The jobs themselves come over stdin:
# water/pulsar/cmds_ported.py of the commerce repo, the code that the next hub update brings anyway.
#   look       changes nothing, on a read-only connection: which jobs would come, what the app shows him now,
#              and whether each weekly one stands on the coming Saturday at eight, comes back and has its reading boxes
#   bring      the same look first; then puts them on his list, in Sticks Platforms. Safe to repeat: never a second one
#   take-back  the way back: takes away those he has not begun
#   helios-look, to-helios, from-helios  his jobs that stand open go to Helios Foundry, onto his own list there, whole (Ray
#              2027-01-01: "They belong to Helios but if I'm logged in as super admin I should manage them"): the app shows him
#              one Mine over all his businesses. Each is put in there first and then taken off here; from-helios is the way back.
#   recipes-look, recipes  his six recipe test batches, which stood in the app's code, onto his own list in Helios, each once
# Only his own account's tasks: when anybody else's change, the run says so and ends red.
# Exit: 0 fine, 1 stopped (the last line says why), 2 refused before anything was looked at.
# The run logs are public: the jobs' short names, yes/no and counts only, never an account or an error's text.
set -uo pipefail

mode=${1:-look}
ROOT_DIR=${PLANT_ROOT:-/home/frappe/PlatformStack/platform}
LOCK=${PLANT_LOCK:-/run/rokct-deploy.lock}
SWITCH_STATE=${PLANT_SWITCH_STATE:-/etc/rokct/one-site/state}

refuse() {
  echo "::error title=Plant jobs::$*; nothing changed" >&2
  exit 2
}

[ $# -le 1 ] || refuse "one action at a time"
case "$mode" in look | bring | take-back | helios-look | to-helios | from-helios | recipes-look | recipes) ;; *) refuse "this action is not known" ;; esac
cd "$ROOT_DIR" 2>/dev/null || refuse "the platform folder is not there"
# The lock of the updates (pulsar_deploy_run.sh): never beside an update, and none starts while this works.
exec 8>"$LOCK" || refuse "cannot open the lock of the updates"
flock -n 8 || refuse "an update is running on the server"
! grep -qE '^phase=(running|stuck)$' "$SWITCH_STATE" 2>/dev/null || refuse "the one-site switch stopped halfway"

code=$(
  cat <<'PY'
import contextlib, os, sys, types

LIST = "api.projects.list_personal_tasks"  # what the app asks for Tasks, Mine


class Halt(Exception):
    """Its text is one of the fixed lines below, so it may stand in the public log."""


def open_hub(write):
    """The hub's own site, as a job runs on it."""
    from pulsar import db, tenancy
    from pulsar.ignition import pulsar_api, services
    from pulsar.tenant_guards import file_conf
    env = dict(os.environ, IGNITION_SITE=os.environ.get("IGNITION_SITE") or os.environ.get("PULSAR_SITE", ""))
    root = os.environ.get("IGNITION_ROOT", "/srv/pulsar")
    url = pulsar_api.db_url(root, env)
    if not url.startswith("postgres") or not tenancy.enabled():
        raise Halt("this is not the one site")
    options = "-c%20statement_timeout%3D60000" + ("" if write else "%20-c%20default_transaction_read_only%3Don")
    database = db.connect(url + ("&" if "?" in url else "?") + "options=" + options)
    database.ddl = lambda sql: None  # the store makes its tables when it opens; here nothing is made
    reg = services.attach_services(pulsar_api.make_registry(database), root, env)
    if os.environ.get("PULSAR_SITE_CONFIG"):
        reg.conf = file_conf(os.environ["PULSAR_SITE_CONFIG"])
    return reg


def jobs_of(source):
    """The jobs' own code, as it came over stdin."""
    plant = types.ModuleType("plant_jobs")
    exec(compile(source, "plant_jobs", "exec"), plant.__dict__)
    if not callable(getattr(plant, "bring_plant_jobs", None)) or not callable(getattr(plant, "take_plant_jobs_back", None)):
        raise Halt("the jobs did not come as expected")
    return plant


def his_account(reg):
    """(the business, how the hub names him there): the platform's own administrator in Sticks Platforms."""
    from pulsar import platform_workspaces as pw, tenancy
    from pulsar.http_api import USER_DOCTYPE
    admin = pw.own_admin()
    if not admin or not pw.is_admin(reg.store, admin):
        raise Halt("the platform's own administrator was not found")
    home = pw.home()
    with tenancy.use(home):
        names = [r["name"] for r in reg.store.own_rows_of(USER_DOCTYPE)
                 if str(r["name"]).strip().lower() == str(admin).strip().lower() and r.get("enabled", 1)]
    if len(names) != 1:
        raise Halt("his account in Sticks Platforms was not found")
    return home, str(admin).strip().lower()  # as space_calls.step_into names him in a business, so the app finds them


def others(reg, name):
    """Everybody else's tasks, to compare before and after."""
    return {r["name"]: r for r in reg.store.own_rows_of("Task") if r.get("owner") != name}


def in_the_app(reg, name, titles):
    """What the app is given for Tasks, Mine: (these jobs that are open, their steps with a timer)."""
    from pulsar import http_api
    http_api._ctx.user = name  # as_administrator puts the caller back
    tasks = [t for t in http_api.WHITELIST[LIST]["fn"](limit=500)["tasks"] if t.get("subject") in titles and t.get("status") != "Completed"]
    return len(tasks), sum(1 for t in tasks for s in t.get("subtasks") or [] if s.get("duration_seconds"))


def weekly_as_they_stand(plant, name):
    """For each weekly job, in yes, no and counts: does the open one lack nothing and fall on the coming Saturday at eight."""
    fx, said = plant.fx, []
    for key, (title, _, repeat, days, _) in plant.JOBS.items():
        if repeat != "Weekly":
            continue
        rows = [r for r in fx.get_all("Task", filters={"owner": name}, fields=["name", "subject", "status"]) if plant._name(r["subject"]) == plant._name(title)]
        still = [fx.get_doc("Task", r["name"]) for r in rows if r["status"] not in ("Completed", "Cancelled")]
        done = sum(1 for r in rows if r["status"] == "Completed")
        for doc in still:
            due = doc.get("exp_end_date")
            marks = (("this Saturday at 8", bool(due) and fx.get_datetime(due) == plant._due(days, None)), ("has a day", bool(due)),
                     ("comes back", doc.get("recurrence") == "Weekly"), ("reading boxes", any(row.get("kind") == "reading" for row in doc.get("subtasks") or [])),
                     ("begun", plant._begun(doc)))
            said.append("%s: %s, rounds done: %d" % (key, ", ".join("%s: %s" % (what, "yes" if is_so else "no") for what, is_so in marks), done))
        if len(still) != 1:
            said.append("%s: %d open" % (key, len(still)))
    return said


def run(reg, plant, what):
    """what(plant, his name) in his business as the server itself; with what the app is given after it."""
    from pulsar import http_api, tenancy
    home, name = his_account(reg)
    titles = {job[0] for job in plant.JOBS.values()}
    with tenancy.use(home):
        with http_api.as_administrator(reg):
            before = others(reg, name)
            got = what(plant, name)
            same = others(reg, name) == before
        with http_api.as_administrator(reg):
            return got, same, in_the_app(reg, name, titles)


def in_helios(reg):
    """(Helios' key, how he is named there): the one business called so, among his own, with him as an owner. Else it stops."""
    from pulsar import platform_workspaces as pw, stick_access, tenancy, tenant_hosts
    from pulsar.http_api import USER_DOCTYPE
    admin = str(pw.own_admin()).strip().lower()
    with tenancy.use(tenancy.PLATFORM):
        keys = [r["name"] for r in reg.store.rows_of(tenant_hosts.BUSINESS_DOCTYPE)
                if not r.get("disabled") and str(r.get("company") or "").strip().lower().startswith("helios")]
    if len(keys) != 1 or keys[0] not in pw.businesses_of(reg.store, admin):
        raise Halt("one Helios among his own businesses was expected")
    with tenancy.use(keys[0]):
        rows = [r for r in reg.store.own_rows_of(USER_DOCTYPE) if str(r["name"]).strip().lower() == admin and r.get("enabled", 1)]
    if len(rows) != 1 or stick_access.OWNER_ROLE not in (rows[0].get("roles") or ()):
        raise Halt("he is not an owner of Helios")
    return keys[0], admin  # as at home: space_calls.step_into names him so, and the app finds them by it


def there(reg, place, what):
    """what() in one business as the server itself."""
    from pulsar import http_api, tenancy
    with tenancy.use(place):
        with http_api.as_administrator(reg):
            return what()


def other_business(mode, reg, write, plant):
    """The moves: to Helios, back from it, and the recipes. write() opens the hub for changes; a look never calls it."""
    for needed in ("open_plant_jobs", "take_in", "let_go", "bring_recipes"):
        if not callable(getattr(plant, needed, None)):
            raise Halt("the jobs did not come as expected")
    (home, name), (helios, his) = his_account(reg), in_helios(reg)
    names = lambda jobs: ": " + ", ".join(job["key"] for job in jobs) if jobs else ""
    if mode.startswith("recipes"):
        got = there(reg, helios, lambda: plant.bring_recipes(his, save=False))
        print("%d would be new on his list in Helios, %d there already" % (len(got["added"]), len(got["there"])))
        if mode == "recipes-look":
            return 0
        reg = write()
        before = there(reg, helios, lambda: others(reg, his))
        with contextlib.redirect_stdout(sys.stderr):
            got = there(reg, helios, lambda: plant.bring_recipes(his))
        same = there(reg, helios, lambda: others(reg, his)) == before
        print("done: %d new; everybody else's tasks are as before: %s" % (len(got["added"]), "yes" if same else "no"))
        return 0 if same else 1
    sides = [(home, name, "Sticks Platforms"), (helios, his, "Helios")]
    (old, me, here), (new, me_there, place) = sides if mode != "from-helios" else sides[::-1]
    jobs = there(reg, old, lambda: plant.open_plant_jobs(me))
    print("%d stand open in %s%s" % (len(jobs), here, names(jobs)))
    print("%d stand open in %s" % (len(there(reg, new, lambda: plant.open_plant_jobs(me_there))), place))
    if mode == "helios-look":
        return 0
    reg = write()
    before = there(reg, old, lambda: others(reg, me)), there(reg, new, lambda: others(reg, me_there))
    with contextlib.redirect_stdout(sys.stderr):
        jobs = there(reg, old, lambda: plant.open_plant_jobs(me))
        done = there(reg, new, lambda: plant.take_in(me_there, jobs))
        gone = there(reg, old, lambda: plant.let_go(me, done))
    left = there(reg, old, lambda: plant.open_plant_jobs(me))
    now = there(reg, new, lambda: plant.open_plant_jobs(me_there))
    same = before == (there(reg, old, lambda: others(reg, me)), there(reg, new, lambda: others(reg, me_there)))
    print("done: %d moved; %d stand open in %s now%s" % (len(gone), len(now), place, names(now)))
    print("%d left in %s%s; everybody else's tasks are as before: %s" % (len(left), here, names(left), "yes" if same else "no"))
    return 0 if same and not left else 1


def main(mode, stream=sys.stdin, open_hub=open_hub):
    begun = False
    try:
        with contextlib.redirect_stdout(sys.stderr):  # nothing the hub's code prints reaches the log
            reg = open_hub(False)  # the first look can't write, whatever comes after it
            plant = jobs_of(stream.read())
        if mode not in ("look", "bring", "take-back"):
            def write():
                nonlocal begun
                with contextlib.redirect_stdout(sys.stderr):
                    hub = open_hub(True)
                begun = True
                return hub
            return other_business(mode, reg, write, plant)
        with contextlib.redirect_stdout(sys.stderr):
            (got, stand), _, shown = run(reg, plant, lambda p, name: (p.bring_plant_jobs(name, save=False), weekly_as_they_stand(p, name)))
        for part, words in (("added", "would be new on his list"), ("filled", "there, and would be completed"), ("there", "there already, or done")):
            print("%d %s%s" % (len(got[part]), words, ": " + ", ".join(got[part]) if got[part] else ""))
        print("the app shows him %d of them now, %d steps with a timer" % shown)
        print("\n".join(stand))
        if mode == "look":
            print("nothing changed, this only looked")
            return 0
        with contextlib.redirect_stdout(sys.stderr):
            reg = open_hub(True)
            begun = True
            act = (lambda p, name: p.bring_plant_jobs(name)) if mode == "bring" else (lambda p, name: p.take_plant_jobs_back(name))
            got, same, shown = run(reg, plant, act)
            if mode == "bring":
                stand = run(reg, plant, weekly_as_they_stand)[0]
        if mode == "bring":
            print("done: %d new, %d completed, %d as they were" % tuple(len(got[part]) for part in ("added", "filled", "there")))
            print("\n".join(stand))
        else:
            print("done: %d taken back" % len(got))
        print("the app shows him %d of them, %d steps with a timer; everybody else's tasks are as before: %s" % (*shown, "yes" if same else "no"))
        return 0 if same else 1
    except Halt as e:
        print("stopped: %s; nothing changed" % e)
    except Exception as e:  # the kind of error only: its text can hold a record
        print("stopped (%s); %s" % (type(e).__name__, "some may be in, run look" if begun else "nothing changed"))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
PY
)
docker compose exec -T -u pulsar app python -c "$code" "$mode" 2>/dev/null
rc=$?
[ $rc = 0 ] || echo "ended with code $rc"
exit $rc
