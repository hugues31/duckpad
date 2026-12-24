# Project Git history and synchronization

Duckpad versions project definitions automatically, even when the project's
`.gitignore` matches them. Git synchronization applies to each project managed
inside Duckpad. Results, uploaded source data, connection credentials, exports and
databases remain outside its declarative repository.

## Commit authors

Project creation, saves, imports, conflict resolutions and reviewed merges record
both the Git author and committer from the authenticated account.

Local accounts use their username and a stable technical address,
`<account-id>@users.duckpad.invalid`. SSO accounts use the name (or preferred
username) and verified email from the validated ID token, refreshed on sign-in.
If those claims are missing or invalid, Duckpad falls back to the account's
username and technical address. Provider claims never change account linkage,
which still uses issuer and subject. Git author information is part of the project
history and travels with it when pushed to a remote.

File edits outside Duckpad have no authenticated actor. The watcher and any
pending external edits finalized before a save or run use
`Duckpad external changes <external@duckpad.invalid>`, rather than attributing
them to whichever account happened to make the next request.

## Tags

A tag names an exact version of the project, such as one that passed acceptance
testing or was delivered. Editors and project admins can select **Create tag**
beside any commit in **History → Git history**; use **Load more** to reach older
commits. In an execution's details, **Tag this run's commit** selects the commit
recorded by that run, even if the branch has changed since it ran. Creating a tag
does not save working files or start a run.

Enter a Git tag name, such as `sales/2026.10.31` or `v1.4`, and an optional
description. Duckpad creates an annotated tag with the authenticated user's commit
identity as tagger, even without a description. The commit must be reachable from a
project branch, a fetched origin branch or an existing tag. An unknown or
unreachable commit is refused. An existing tag name returns a conflict (409), as
does a name nested with an existing tag: Git cannot store both `v1` and `v1/rc`.
Tags cannot be moved or deleted in Duckpad; create a new tag to correct a version.

History marks tagged commits and shows their tags and descriptions, for readers too.
**Compare versions** suggests tags for either side, using their explicit
`refs/tags/<name>` references to avoid ambiguity with branch names. In **New
branch**, **Another branch or a tag** also offers tags. Tags stay local: fetch
retrieves only origin branches, and a push sends only the branch's versions.

## Compare versions

Comparisons open in the **Flow** tab, on the flow itself. Open them from:

- **History → Compare versions**. On a branch, this shows what the branch
  changed since it left the branch it merges into. On main, it compares the
  latest version with the one before it.
- **See changes** beside a commit in **History → Git history**. This compares
  the commit with its first parent.
- The comparison links of the AI assistant and of run approvals.

The page address names both versions, so a comparison can be shared and
survives a reload.

The bar above the flow has two pickers, **Before** and **After**. Each one
offers:

- local and fetched remote branches;
- tags, named by their explicit `refs/tags/<name>` reference;
- saved versions, with **Load more** to reach older history;
- **Working files**.

To enter any commit ID, tag or branch name, use **Another reference (commit,
tag…)**. **Swap A/B** exchanges the two versions. **Close comparison** returns
to the editor. Working files are captured each time the comparison loads.
Captures are bounded in memory and expire on server restart.

### Reading changes on the flow

The flow is drawn once, with the elements of both versions:

- Added (`+`), modified (`~`) and removed (`−`) steps are outlined and carry a
  badge. You can tell them apart without color. A removed step stays in place,
  faded.
- A component instance whose definition changed says how many changes it holds.
  Double-click it to open it; the path above the flow leads back.
- A step that did not change but follows a processing change is marked **May
  change**. This includes a step bound to a changed variable. Unchanged steps
  are dimmed.
- Added and removed links follow the same colors.

**Before** and **After**, above the flow, switch between the two versions'
shapes.

The list on the left describes each change in words. Each entry names the
changed element and gives a line per changed field, such as
**minimum: 0 → 10**. Entries are grouped under **Processing** and **Names and
documentation**. A move alone is not a change to read: moved elements appear
only with **Show moved elements**.

Selecting an entry or a step opens its details on the right:

- each changed field before and after;
- for SQL or Python, **Show the code difference** with a read-only diff editor;
- the steps using a changed template or variable;
- **Element history**, which opens the element's history.

**Technical details** holds the file and the changed fields as stored.

Without a selection, the right panel summarizes the comparison: the two
versions with their author and date, the counts of changes, and the results
that may change. Potential impact follows dependencies in both versions,
including nested component paths and before/after wiring. It is partial, static
analysis: it does not resolve runtime schemas or prove that values changed.
Invalid or unsupported definitions are reported. Comparing never runs SQL,
reads source data, publishes outputs, switches branches or flushes external
edits.

**Element history**, also opened by **View change history** in the node
inspector's **Info** tab, filters **History → Git history** by a node,
template or component. Like the **Info** tab's summary, it lists the changes
made in the latest 10,000 commits. **All elements** removes the filter.

![Two branches compared on the flow: the modified step stands out, with its parameter before and after](images/git-comparison.png)

## Branches and reviewed merges

The branch picker in the top bar shows the open branch. Select it to see the
project's branches: search them, and select one to open it. Each local branch
says, in one line, what it would bring to the branch it merges into. Branches
that exist only on origin are listed under **On origin only**; opening one
creates the local branch of the same name. The picker also holds **New
branch…** and **Manage branches and synchronization**, which opens **History →
Branches & synchronization**.

![The branches of a project, with what each one would bring to the branch it merges into](images/git-branches.png)

The **Branches** tab lists each branch with who changed it last and when, and
what it would bring to the branch it merges into:

- **N versions not in main yet**, and **N conflicts with main** when the merge
  would ask for choices;
- **Merged into main** once every version is there, or **No change yet** for a
  branch that did not change since it was created;
- unsaved edits waiting for a resolution, and how the branch stands with origin.

Its actions are **Open**, **See changes**, which shows on the flow what the
branch changed since it left the branch it merges into, and **Merge into
main…**, which opens the merge review. A merged branch also offers **Delete**.
The **⋯** menu of each branch holds **New branch from here**, merges into the
other open branches and **Delete…**. Opening a branch preserves the other
worktrees.

In **New branch**, enter a complete name such as `experiment/my-change`.
Git does not allow names ending in `/`, so `experiment/` alone is incomplete.

![Create an experimental branch from the current saved version](images/new-branch.png)

The new branch starts from:

- **The latest version of** the open branch, by default;
- **An earlier version of** that branch: browse its saved versions by message,
  author and date, search the loaded versions or use **Load more** to reach older
  history. Opening a version from the History page preselects it;
- **Another branch or a tag**, at its latest version.

**Create and open** opens the new branch right away. It merges into the branch
it starts from: that origin is recorded locally when the branch is created, and
branches without a recorded origin merge into main.

Results belong to each worktree: a new branch starts without results, and those
of the source branch are not copied.

**Compare & merge**, in the Flow tab, opens a merge review into the branch the
open branch merges into. To merge into another branch, use **Merge into …** in
the branch's **⋯** menu.

The review opens on the Flow tab of the destination, like a comparison: the flow
shows what the merge changes in the destination, with the same marks. The bar
names the source and destination branches. The list on the left starts with
**Conflicts to resolve**. Each conflict names its element and field, such as
**Regional revenue · minimum**, and offers three choices with their values:

- keep the destination's version;
- take the source's version;
- keep the original value from the common base.

Selecting the conflict's name finds the element on the flow. The project
`.gitignore` is reviewed and merged as a text file too, so a pull keeps a
collaborator's edit to it. A conflict in `variables.json` names its variable
and field, such as **Variable order_status · prod value**, so each variable is
resolved on its own. Measures, relationships and verified questions of
[published datasets](CATALOG.md#say-what-a-dataset-means) merge one by one: two
branches can change different measures of a dataset. The same measure changed on both
sides is one conflict, such as **Order margin · Measures · revenue**, whose choices
show only what differs. A conflict over a whole file opens a side-by-side
comparison of the two versions. Each choice recomputes the proposed changes and
validates the combined definitions, references, ports and graph. Correct
invalid definitions on their branch and start a fresh review.

**Merge into <destination>** requires all conflicts and validation errors to be
resolved. The server rejects changed heads (including same-content commits),
pending external saves, changed fetched state and changed remote configuration;
**Review the merge again** then starts a new review of the same branches. A
review never saves dirty work to succeed. Cancelled or rejected reviews leave
local work intact. Successful integration retains both parents when the source
was not already integrated. Execution remains a separate manual action; merging
never pushes.

After integrating a branch other than main, **Delete branch <name>** opens the merge
destination and removes the integrated local source branch, its worktree and retained
results. If cleanup is refused, the branch is kept and the reason appears on the
destination.

To remove a branch later, open **History → Branches & synchronization →
Branches** and select **Delete** beside a merged branch, or **Delete…** in the
**⋯** menu of any other one. Deletion checks the branch against main: confirm the
branch name and removal of its worktree and results. A disabled **Delete…** says
why main, the open branch, unsaved changes, untracked files, locked worktrees,
active executions or versions not merged into main prevent deletion. If another
session deletes the branch you have open, a notification says so and you return to
the project's main branch. Cleanup is always explicit; no branch is deleted
automatically and branches on origin are never deleted.

### Data impact

The merge summary lists the outputs of steps whose processing changed. Each
output must have current, complete results on both local branches in the
selected environment. No data is stored for this: the section reads the results
each branch keeps from its last run. For each output, it shows row counts before
and after and the added, removed or retyped columns.

**Calculate row changes** compares the destination's output with the source
branch's output, only when requested and in memory. It gives the numbers of
added, removed and changed rows and a few example rows, with old values struck
through beside new ones. It does not predict the unexecuted merge proposal or
run SQL nodes.

Without a comparison key, whole rows are compared, duplicates included, as
additions and removals. Select a common, unique, non-null column to tell changed
rows from added or deleted keys. Row comparisons use the common columns of
matching types and support up to 50,000 rows per output. Column changes remain
available for larger outputs or changed types. Stale, incomplete, partitioned
and remote-only outputs are excluded. Results replaced since the section loaded
are rejected; reload the section before calculating again.

**Schema impact**, at the end of the merge summary, checks the proposed merged
definitions without running either branch. It reports column changes,
downstream compilation failures and affected exports; see
[Lineage coverage](LINEAGE.md).

### Published datasets

A merge into main changes what readers of the catalog get. The merge summary lists
the [published datasets](CATALOG.md) to look at first. It never prevents merging:

- a measure, relationship, grain, default date or verified question reads a column
  that the merge removes;
- the calculation of the dataset changes, but neither its description nor its
  measures do: check that they still say what it computes;
- new columns stay out of the catalog until someone shows them in **Publication**.

### Concurrent saves

If another tab or user saves the same branch while you change it, select **Save
resolution**. The **Simultaneous saves** dialog says who saved and when. Every
change that does not touch the same point is kept, from both saves; only the
points you both changed ask for a choice:

- **Keep my change**;
- **Keep <name>'s**, the saved version;
- **Keep the original value**, the one both started from.

Each choice shows the value it keeps, or the changed line of a file. **Compare
the code** opens the two versions of a file side by side, or inline in a narrow
window. **Save changes** applies the choices once every point has one; **Later**
keeps the conflict for another time.

![A simultaneous SQL edit, with a choice for the point both saves changed](images/conflict-resolution.png)

**Combine by hand…** edits the result instead: the right side of each file diff,
or the **Combined value** of an individual field. The initial result uses your
change for conflicts and keeps the other changes of both saves. Expand **Original
version** to see the content both started from. Strings accept plain text; other
field values accept JSON. A deletion conflict also offers a checkbox to keep or
remove that content; content your change deleted is kept from the saved version.
If the saved files changed again, review the refreshed conflict before retrying.

## Origin, fetch, pull and push

A project administrator opens **Project settings → General → Connect or configure
a Git repository** to configure one **origin** and an explicit mapping from
the current local branch to its remote branch. Origin is shared across worktrees;
each branch has its own mapping. Settings live in instance metadata and Git's
shared configuration, outside versioned project files. Disconnecting origin keeps
local work and commits. External edits to origin's URL require reviewing and
saving its configuration again in Duckpad.

Use SSH (`git@example.com:team/project.git` or
`ssh://git@example.com/team/project.git`) or HTTPS without credentials (for example
`https://example.com/team/project.git`). Passwords, tokens, URL query strings,
`.` or `..` path segments and unsupported transports are rejected, and the origin
must be allowed by the instance's [Git hosts](#network-credentials). Authentication
errors never echo raw Git output. Each network operation has a 30-second limit.

Without a remote, no synchronization button appears in the top bar. With a remote,
one status button shows incoming and outgoing version counts, such as **↓2 ↑1**,
and opens the **Git synchronization** tab of **Branches & synchronization**.

The tab says in one sentence where the open branch stands with origin, such as
**main has 2 versions that are not on origin yet**, with the repository, the
tracked branch and when origin was last fetched. Below, **Not on origin yet**
lists the versions a push would send and **New on origin** those a pull would
bring, by message, author and date. **Origin settings** holds the repository
address and the remote branch; **Technical details** holds the raw state and the
commit IDs.

![The open branch has versions to push to origin](images/git-sync.png)

1. **Fetch**, including the fetch performed by Pull and Push, updates
   remote-tracking references and the last successful check. It
   does not change local branches or project files. The status distinguishes an
   unverified remote, up-to-date/ahead/behind/diverged branches, a first push,
   a deleted remote branch and unrelated histories.
2. **Pull…** fetches current remote knowledge and opens the same review as a
   local merge, on the flow. Unrelated or invalid incoming definitions cannot be
   adopted.
3. **Push…** fetches current remote knowledge and shows on the flow what the
   push sends, like a comparison. **Push**, in the bar above the flow, sends
   those exact versions to the displayed branch. If the branch or origin changed
   since, **Review again** shows the new versions first. The fetched remote head
   must be an ancestor. An exact-head lease rejects a remote race, including an
   update between inspection and push. This lease never authorizes a
   non-fast-forward replacement. Pull and merge incoming versions before
   retrying a divergence. Recreating a deleted remote branch requires an explicit
   checkbox.

Publication and adoption validate the complete reachable history for allowed
declarative files, regular file modes and the project `.gitignore`. A deleted
non-project file still exists in history and therefore blocks synchronization.
Later checks read only the commits made since a validated one, so the first push
of a project with a long autosave history reads it once, at about 200,000 commits
in 3 seconds. A history with more than 1,000,000 commits that were never
validated requires a smaller project repository. These checks do not inspect data
sources or run project SQL.

Readers can inspect authorized comparisons, history and synchronization state.
Project editors can create/open branches, fetch, review/apply integration, publish
and clean up integrated work; they fetch and publish with their own SSH key.
Configuring/disconnecting origin or changing its mapping requires project
administrator access.

### Clone the project in VS Code

With origin configured, open **Code → Open in VS Code**, allow the browser to
launch VS Code, and choose a local folder for the clone. Readers can use the
link too. Git on your computer authenticates with your own Git-host credentials.

Check out the remote branch mapped to the Duckpad worktree you want to update.
Edit the project files in VS Code, commit and push to that branch. Back in the
same worktree, choose **Git synchronization → Pull…**, review the incoming
changes and merge them. If origin is empty, push the Duckpad branch with
**Push…** before cloning.

## Network credentials

Network Git never uses the credentials of the server account. Fetch, `ls-remote`
and push run with the SSH key of the account that triggers them for SSH origins,
and without any credentials for HTTPS origins, which therefore reach only public
repositories.

**Account SSH keys.** Every account, local or SSO, can generate an ed25519 key pair
in **User settings → SSH key for Git**. Duckpad shows only the public key and its
SHA256 fingerprint: add the public key to your account on the Git host, such as
Bitbucket, GitHub or GitLab. The private key is stored in the instance database
like connection secrets; the API never returns it and Duckpad never logs it.
**Regenerate key** replaces the pair, so the previous key stops working at once,
and **Delete key** removes it. Deactivating an account deletes its key, and a
reactivated account must generate a new one. Duckpad does not import personal
private keys. Without a key, fetching or publishing over SSH reports an error that
links to User settings.

Git and SSH run in an isolated environment, without the server account's keys,
agent, credential helpers, global configuration, or global ignore and attributes
files. Temporary private-key copies use mode 0600, are removed after use or at the
next startup following a crash, and are never included in backups.

**Trusted Git hosts.** In **Instance settings → Git hosts**, instance administrators
list trusted SSH host keys in `known_hosts` format, one `host key-type key` line per
key. Write `[host]:port` for a port other than 22; wildcards, hashed host names and
markers are not supported. Get the keys with `ssh-keyscan` or from your provider,
and compare their fingerprints with the ones that it publishes. Optional allowed
origin prefixes end with `/` or `:`, for example `git@bitbucket.org:my-workspace/`.
An origin is allowed when:

- for SSH, its host and port have a trusted key and, if prefixes exist, the URL
  starts with one of them;
- for HTTPS, the URL starts with an allowed prefix. HTTPS always needs one.

Duckpad refuses to save an origin outside these rules, and refuses to fetch or
publish when the saved origin is no longer allowed.

**Consent bound to the URL.** Before the first use of their key for a project's
origin, and again after every origin change, a user confirms the exact URL that
Duckpad displays. The consent records the account, the project and the URL.
Without it, fetch and push are refused with a 409 response whose detail,
`{"code": "ssh_consent_required", "url": "..."}`, lets the interface ask for
confirmation. Changing the origin forgets every consent of the project, even when
an earlier URL comes back. A project administrator therefore cannot point origin
to an editor's private repository and read it through the editor's key without
the editor seeing the URL.

Keys, trusted hosts and consents are instance metadata, outside project files.
Per-project read-only deploy keys for automation and per-user HTTPS tokens are
not supported. On Bitbucket Cloud, repository access
keys are read-only, so publishing requires the user's key on their own account.

## Automatic commit subjects

Subjects are derived from the actual saved semantic changes. They use English
Conventional Commits: `feat` for processing changes, `docs` for descriptions/names,
`style(canvas)` for movement, and `chore(merge)` for integration. Imports and
conflict resolution retain their context;
external batches are marked `[external]`.

Single-element subjects identify the action and readable name. Multi-element
saves report accurate counts and include a bounded body of affected elements,
fields and categories. Parameter values and SQL statements are omitted. No-op
saves add no commit, and ordinary edits require no commit dialog.
