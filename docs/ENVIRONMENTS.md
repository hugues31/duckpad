# Environments

Run the same project against different connection settings and variable values.
The environment selector in the top bar chooses the execution context; switching
it never launches a run. Results are separate for each branch and environment.

Instance admins manage environments in **Instance settings → Environments**.
Each has a stable identifier, an editable label, a color, a **Confirm every
run** option, and a **Feeds the catalog** option. Fresh instances include `dev`
without confirmation and `prod` with confirmation and **Feeds the catalog**
enabled.
Labels and colors appear in the workspace selector and connection settings.
Changing them does not change project Git history or invalidate results.

Only one environment carries **Feeds the catalog** at a time: enabling it on one
environment automatically removes it from the previous one. On upgrade, `prod`
receives it if present; otherwise no environment is selected and the
[Catalog](CATALOG.md) page prompts an administrator to choose one. The Catalog
lists and refreshes schemas from this environment.

New environments start with empty connection values. Configure them in
**Connections** before running. Deleting an environment requires confirmation,
removes its connection values and clears cached results, but preserves execution
history. Deleting the environment that feeds the catalog warns that the catalog
will stop receiving updates until another environment is chosen; published
datasets keep their last copy. Active runs
must finish or be stopped first. At least one environment must remain.

The confirmation option applies to workspace pipeline/node and browser Job
launches; the server checks it too. API launches remain non-interactive. This is
an execution safeguard, not a replacement for project permissions.

![Environment labels, colors and confirmation policies in instance settings](images/environments.png)

[Project variables](VARIABLES.md) can override business values per environment.
[Connections](CONNECTORS.md) hold resource settings and credentials outside Git.
