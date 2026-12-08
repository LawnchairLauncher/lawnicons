# Lint Icons Guide
[`lint_icons.py`](/lint_icons.py) is a tool used to verify that the provided icons adhere to [the Lawnicons guidelines](../CONTRIBUTING.md).

For Mac/Linux users, you can simply type `./lint_icons.py` to run the program. Otherwise, you must run `python3 ./lint_icons.py`.

## Summary of usage
```console
./lint_icons.py [inputs] [-h]
                [--verbose]
                [--format {text,json}]
                [--output-file FILE]
                [--speed {fast,medium,slow}]
                [--workers N]
                [--exceptions FILE]
                [--recheck RULE]
                [--all]
                [--full]
                [--report FILE]
```

## Running the linter
### Checking specific files or directories
You can pass one or more files or directories as arguments. If a directory is provided, it will be searched recursively for SVG files.

```console
python3 ./lint_icons.py svgs/
python3 ./lint_icons.py svgs/icon1.svg svgs/icon2.svg
```

### Verbose mode
By default, only warnings and failures are shown. Use the `--verbose` flag to see all checks, including those that passed.

```console
python3 ./lint_icons.py svgs/ --verbose
```

## Formatting output
The linter supports `text` (default) and `json` output formats. You can also redirect the output to a file.

```console
python3 ./lint_icons.py svgs/ --format json --output-file results.json
```

## Check Complexity
The `--speed` flag controls the depth of analysis:
- `fast`: Only regex/string-based checks.
- `medium`: Includes XML tree parsing.
- `slow`: Includes full geometry analysis using `svgelements` (default).

```console
python3 ./lint_icons.py svgs/ --speed medium
```

## CPU load / throttling

Use `--cpu-load PCT` to reduce CPU usage. The script measures busy time per icon
check and sleeps after each check so that `busy / (busy + pause) ~= PCT`.

For predictable total load, combine it with `--workers 1` (otherwise total load
is roughly `workers * PCT`).

A full slow scan costs roughly 1 s/icon per core on this icon set. With
`--workers 1 --cpu-load 30` that becomes about 3.3 s/icon, i.e. several hours
for all 11 460 SVGs. Progress is printed every 100 icons, so large scans show
steady output.

```console
python3 ./lint_icons.py --recheck C10 --workers 1 --cpu-load 30
```

## Rechecking icons from low-quality-icons.json

`--recheck RULE` updates `low-quality-icons.json` for one rule at a time. By
default it checks only the icons already listed with that rule and:

- removes the rule from icons that are now clean;
- removes an icon from the list when no problems remain.

Other rules and their feedback are left untouched. The recheck always uses
slow-speed analysis, because the selected rule may need full geometry.

```console
python3 ./lint_icons.py --recheck C10
python3 ./lint_icons.py --recheck C10,Q01
```

`--all` does **not** mean “check all rules”. It only widens the *file* scope of
a `--recheck`: instead of just the icons listed for the selected rules, every
SVG under `svgs/` is checked. Only the rules passed to `--recheck` are updated;
icons that newly fail those rules are added.

```console
python3 ./lint_icons.py --recheck C10 --all
```

`--all` on its own is an error: there is no rule list whose scope it could
widen.

### Refreshing the whole report

`--full` widens **both** the file scope and the rule scope: every SVG under
`svgs/` is checked against **all registered rules**, and the report is
updated/added/removed accordingly. It is equivalent to
`--recheck <all rules> --all`, but shorter and automatically includes any rule
added later.

| Command | Files scanned | Rules checked / updated |
|---|---|---|
| `--recheck Q01` | icons listed for Q01 | Q01 only |
| `--recheck Q01 --all` | all SVGs | Q01 only |
| `--full` | all SVGs | all rules |

```console
python3 ./lint_icons.py --full
```

For a dry run, point `--report` at a copy first; `--workers` and `--cpu-load`
control the load:

```console
cp low-quality-icons.json /tmp/lq-after.json
python3 ./lint_icons.py --full --report /tmp/lq-after.json --workers 8
```

`--full` cannot be combined with `--recheck` or positional inputs; it always
uses slow-speed analysis. Progress is printed to stderr every 100 icons.

The command prints a short summary to stderr. With `--all`/`--full` it starts
with the scan scope (`scanning all N SVG(s)`); without them it reports how many
listed icons were found. The final line shows checked / still flagged / clean,
then updated / removed / added. `--report` points at another problem list; SVG
files are always resolved under `svgs/` in the repository root.

## Managing Exceptions
If an icon fails a rule but is intentionally designed that way, you can add it to an exceptions file (default is `exceptions.json`). Icons listed here for a specific rule will be marked as `EXEMPT` instead of `FAIL`.

Example `exceptions.json`:
```json
{
  "C06": ["icon_name.svg"],
  "C10": ["another_icon.svg"]
}
```
