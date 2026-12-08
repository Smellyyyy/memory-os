# Ontology: typed registries

The head project's `references/ontology/` replaces prose registries with typed YAML records: a
fixed field contract per entity type, links by id, one id in exactly one file, `last-verified` on
every record, one lint. A record costs about 50 tokens; a prose registry row cost about 230 and
prose registries turn into logs.

## Files

| File | Type | Holds |
|---|---|---|
| `schema.yaml` | the contract | required fields, allowed fields, link targets per type |
| `projects.yaml` | `project` | one record per Claude Code project (the registry rule 10 updates) |
| `boxes.yaml` | `box` | machines: OS, hardware, endpoints, services |
| `services.yaml` | `service` | load-bearing daemons, timers, scheduled tasks (rule 8) |
| `accounts.yaml` | `account` | how to reach each external vendor or service: route, auth, endpoint |
| `assets.yaml` | `asset` | things a project owns: a store, a repo, a data dir, a device, a backup set |
| `models.yaml` | `model` | weights files and served checkpoints |
| `actions.yaml` | `action` | verbs: wrappers, tools, ticket kinds, procedures Claude may run |
| `rules.yaml` | `rule` | standing bans and gates that records reference by id |
| `facts.yaml` | `fact` | standalone verified facts linked by `about`; the shared-facts registry |

A project may own `<project>/references/ontology.yaml` for the nouns and verbs only it uses; its
records link to head-project ids by name and never copy them. `projects.yaml` `ontology:` points the
lint at it.

## A record

```yaml
- id: delegate-queue              # kebab-case, unique across every file
  box: my-laptop
  unit: delegate-queue            # the scheduled task / service name
  port: null
  owner: admin
  load-bearing: true
  status: live                    # live | stopped | parked | retired | unreachable | active
  rules: [never-raw-restart-queue]
  doc: docs/delegation.md         # the ONE prose file for operating notes; read only when needed
  last-verified: 2026-10-24
```

A record has ONLY its schema fields. Anything else is history and goes to the record's `doc:` file
or `docs/archive/`. A YAML 1.1 reader turns a bare `on:` into `True`: the action field is `target`.

A shared fact:

```yaml
- id: payer-portal-mfa-reset-2026-10-01
  text: "The payer portal locks the account after three MFA failures; the reset is a phone call to the provider line, not the web form (tested 2026-10-01)."
  about: [payer-portal]
  source: "support call 2026-10-01; memory file reference-payer-portal-login"
  last-verified: 2026-10-01
```

The decision rule for what is shared: it names a vendor, API, service, box, or another project's
tool. Memory keeps the id.

## Lint

`python tools/ontology_lint.py [--root <dir>]` (default: `references/ontology` next to `tools/`).
Prints `ERROR` and `WARN` lines; exit 0 when clean. Checks: unknown type or field, missing required
field, bad status, bad date, duplicate id, dangling link, wrong link target type, `last-verified`
older than 90 days (warning). Run it after every registry edit and at end-session. Set
`ONTOLOGY_PROJECT_BASE` when project-owned ontology paths are relative to something other than
your home directory.

## Reading it

Recall indexes every record as its own chunk, so a prompt that names an id or a vendor surfaces the
record. `kb search '<id>'` finds it by hand. A `doc:` file is read only when a task needs operating
notes.
