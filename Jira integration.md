# Jira integration: step-by-step guide

A follow-along guide for adding Jira to Daily Job Hunter, from creating an account to the app creating Jira
issues itself. Tick the boxes as you go. If a step is unclear or a screen looks different, ask.

> Atlassian changes menu names from time to time. If a button isn't where this guide says, look for the
> closest match, or ask me and say what you see on screen.

---

## 0. What "integrating Jira" means here

There are two separate things you can do, and this guide covers both, in this order:

| Part | What it is | What you learn |
|------|------------|----------------|
| **A. Jira for managing this project** (sections 1–7) | Plan and track the work on Daily Job Hunter in Jira: a backlog, sprints, a board, with every commit and branch linked to its Jira issue | How software teams actually work: Scrum, issues, workflows, JQL, Git ↔ Jira links |
| **B. The app talks to Jira** (sections 8–10) | Daily Job Hunter calls the Jira REST API itself, for example to open a Jira issue when an application needs your input or a run fails | REST APIs, authentication with API tokens, writing an integration with tests |

Part A is useful on its own. Part B builds on it, and we'll write that code together (with tests, like
every other phase).

---

## 1. Create a free Atlassian account and Jira site

- [ ] Go to **https://www.atlassian.com/software/jira/free** and click **Get it free**.
- [ ] Sign up with an email you'll keep (a personal one is fine) and verify it from the email Atlassian sends.
- [ ] When asked for a **site name**, pick something short, e.g. `vinay-dev`. Your Jira will live at
      `https://vinay-dev.atlassian.net`. **Write this URL down**: you'll need it in Part B.
- [ ] If it asks what you'll use Jira for, choose **Software development**.
- [ ] If it asks about a plan, stay on **Free** (up to 10 users, no card needed).
- [ ] Skip inviting teammates for now.

✅ **Done when:** you can open `https://<your-site>.atlassian.net` and see Jira.

---

## 2. Create the project

- [ ] **Projects → Create project**.
- [ ] Template: **Scrum** (backlog + sprints; you learn more from it than from Kanban).
- [ ] Project type: **Team-managed** (simpler settings, fine for one person).
- [ ] Name: `Daily Job Hunter`. Key: **`DJH`**. The key is the prefix of every issue (`DJH-1`, `DJH-2`, ...),
      and it's how commits get linked later, so keep it short.

✅ **Done when:** you see an empty board for the DJH project.

---

## 3. Learn the core ideas (15 minutes of reading, worth it)

| Term | Meaning | In this project |
|------|---------|-----------------|
| **Issue** | One piece of work, with a key like `DJH-7` | "Show watcher as alive during backoff" |
| **Epic** | A big piece of work containing many issues | "Live activity logs" |
| **Story** | Something a user gets ("As a user I want…") | "As a user I want to see when the next email is due" |
| **Task** | Technical work with no direct user-facing change | "Add an index on activity_events.level" |
| **Bug** | Something that is broken | "Page says watcher is dead during Gmail outage" |
| **Sub-task** | A step inside one issue | "Write the failing test" |
| **Backlog** | The ordered list of everything not started yet | |
| **Sprint** | A fixed time box (1–2 weeks) with a chosen set of issues | "Sprint 1: tidy up live logs" |
| **Board** | The sprint's issues in columns: To Do → In Progress → Done | |
| **Workflow** | The statuses an issue moves through | To Do → In Progress → Done |
| **Story points** | A rough size estimate (1, 2, 3, 5, 8) | Optional for a solo project |
| **JQL** | Jira's search language | `project = DJH AND status != Done` |

---

## 4. Fill the backlog with this project's real work

The best way to learn is to use real work, and this project has some already.

### 4.1 Create the epics

- [ ] In the **Backlog** (or **Timeline**) view, create these epics:
  1. `Live activity logs: follow-ups`
  2. `Jira integration` (Part B of this guide)
  3. `Job discovery coverage`

### 4.2 Create issues under the epics

Under **Live activity logs: follow-ups**, create these issues. They're the minor points from the final code
review on 2026-11-29 that we decided to leave for later:

| Type | Summary |
|------|---------|
| Bug | Watcher shows "hasn't checked in N min" during Gmail error backoff, though it's alive |
| Bug | A run started by the email watcher can be labelled "Task Scheduler" if the trigger time is written late |
| Bug | In fallback mode (task not installed) the watcher heartbeat stops during the reply run |
| Task | Show emails sent outside any run in the Activity tab |
| Task | Exclude `data/private` from OneDrive sync (the database is written every 20 s) |
| Task | Add an index on `activity_events.level` |

Under **Job discovery coverage**:

| Type | Summary |
|------|---------|
| Task | Set up new Naukri job alerts for the current target roles |
| Story | Add more company boards to `config/companies.yaml` |

Under **Jira integration**, add one Story per step of sections 8–10 (you'll fill these in as you go).

- [ ] For each issue, open it and add a short **description** (what and why) and, if you like, **story points**.
- [ ] Drag the backlog into priority order, most important at the top.

✅ **Done when:** the backlog has ~10 issues across 3 epics.

---

## 5. Run your first sprint

- [ ] In **Backlog**, click **Create sprint**. Drag 2–4 small issues into it.
- [ ] **Start sprint**. Give it a goal (e.g. "Tidy up live logs") and a duration of **1 week**.
- [ ] Open the **Board**. When you start work on an issue, drag it to **In Progress**; when finished, to **Done**.
- [ ] At the end of the week: **Complete sprint**. Unfinished issues go back to the backlog or the next sprint.
- [ ] Look at **Reports → Burndown chart** to see how the sprint went.

Tip: real teams hold a short **retrospective** after each sprint: what went well, what didn't, one thing to
change. Writing three lines in a Jira comment or a note is enough for a solo project.

---

## 6. Learn a little JQL

Use **Filters → Advanced issue search**, switch to **JQL**, and try:

```
project = DJH AND status != Done ORDER BY priority DESC
project = DJH AND issuetype = Bug
project = DJH AND sprint in openSprints()
project = DJH AND updated >= -7d
project = DJH AND "Epic Link" = DJH-1          (company-managed style; in team-managed use: parent = DJH-1)
```

- [ ] Save one as a filter, e.g. **"DJH open bugs"**.

---

## 7. Connect GitHub to Jira

Once this is set up, every branch, commit and pull request that mentions `DJH-12` shows up inside issue
DJH-12.

### 7.1 Install the app

- [ ] In Jira: **Apps → Explore more apps**, search **"GitHub for Jira"** (made by Atlassian), and install it.
- [ ] Follow its setup: **Connect GitHub organization** and sign in to GitHub. Allow access to **only** the
      `daily-job-hunter` repository (choose "Only select repositories").
- [ ] Wait for the first sync to finish (a few minutes).

### 7.2 Use issue keys in your work

| Where | Example | Result |
|-------|---------|--------|
| Branch name | `DJH-12-watcher-backoff` | Branch appears in DJH-12's "Development" panel |
| Commit message | `DJH-12 Treat backoff as alive on the Logs page` | Commit appears in DJH-12 |
| Pull request title | `DJH-12 Watcher backoff fix` | PR and its status appear in DJH-12 |

### 7.3 Smart commits (optional)

Commands inside a commit message act on the issue:

```
DJH-12 #comment Fixed the threshold, tests added
DJH-12 #time 1h 30m
DJH-12 #done
```

`#done` moves the issue to the status called Done. Smart commit commands only work if the **email on your Git
commits matches your Atlassian account email**. Linking works either way.

- [ ] Try it: create an issue, make a branch with its key, commit, push, and check the issue's **Development** panel.

✅ **Done when:** a commit shows up inside a Jira issue.

> When you work with me (Claude) on an issue, tell me its key, e.g. "work on DJH-12". I'll use it in the
> branch name and commit messages.

---

## 8. Get an API token (start of Part B)

The app (and the tests you'll do by hand next) sign in to Jira with **your email + an API token**. It never
uses your password.

- [ ] Go to **https://id.atlassian.com/manage-profile/security/api-tokens**.
- [ ] **Create API token**, label it `daily-job-hunter`, and pick an expiry (tokens expire; a year is the
      usual maximum, so put a reminder in your calendar).
- [ ] Copy the token **immediately**. Atlassian shows it only once.
- [ ] Store it in the project's `.env` file (it is git-ignored, so it never reaches GitHub):

```
JIRA_BASE_URL=https://<your-site>.atlassian.net
JIRA_EMAIL=<your Atlassian login email>
JIRA_API_TOKEN=<the token>
JIRA_PROJECT_KEY=DJH
```

⚠️ **Security rules**
- Never paste the token into a chat, an issue, a commit or a screenshot.
- If it ever leaks, **revoke** it on the same page and create a new one.
- The app's log redaction already hides emails. We'll add the token to the redaction list when we build Part B.

---

## 9. Talk to the Jira REST API by hand (PowerShell)

Before writing code, see the API work with your own eyes. Open PowerShell in the project folder.

### 9.1 Set up the credentials (this terminal only)

```powershell
$site  = "https://<your-site>.atlassian.net"
$email = "<your Atlassian login email>"
$token = "<your API token>"        # or copy it from .env; close this terminal when done
$auth  = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("${email}:${token}"))
$headers = @{ Authorization = "Basic $auth"; Accept = "application/json" }
```

### 9.2 Who am I? (checks the login works)

```powershell
Invoke-RestMethod -Uri "$site/rest/api/3/myself" -Headers $headers | Select-Object displayName, accountId
```

You should see your name. A **401** error means the email or token is wrong.

### 9.3 Create an issue

```powershell
$body = @{
  fields = @{
    project   = @{ key = "DJH" }
    issuetype = @{ name = "Task" }
    summary   = "Test issue created from PowerShell"
    description = @{ type = "doc"; version = 1; content = @(
      @{ type = "paragraph"; content = @( @{ type = "text"; text = "Created through the Jira REST API." } ) }
    ) }
  }
} | ConvertTo-Json -Depth 10

Invoke-RestMethod -Method Post -Uri "$site/rest/api/3/issue" -Headers $headers `
  -ContentType "application/json" -Body $body
```

The reply contains the new key (e.g. `DJH-11`). Open it in Jira.

> The **description** uses "Atlassian Document Format" (a JSON tree), not plain text. That's the v3 API.
> It looks heavy, but the app code will build it for you.

### 9.4 Search with JQL

```powershell
$jql = [uri]::EscapeDataString("project = DJH AND status != Done")
(Invoke-RestMethod -Uri "$site/rest/api/3/search/jql?jql=$jql&fields=summary,status" -Headers $headers).issues |
  ForEach-Object { "$($_.key)  $($_.fields.status.name)  $($_.fields.summary)" }
```

### 9.5 Move an issue to Done

```powershell
$key = "DJH-11"
(Invoke-RestMethod -Uri "$site/rest/api/3/issue/$key/transitions" -Headers $headers).transitions |
  Select-Object id, name                       # find the id of "Done"
$move = @{ transition = @{ id = "<id of Done>" } } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$site/rest/api/3/issue/$key/transitions" -Headers $headers `
  -ContentType "application/json" -Body $move
```

### 9.6 Add a comment

```powershell
$comment = @{ body = @{ type = "doc"; version = 1; content = @(
  @{ type = "paragraph"; content = @( @{ type = "text"; text = "Hello from the API" } ) } ) } } | ConvertTo-Json -Depth 10
Invoke-RestMethod -Method Post -Uri "$site/rest/api/3/issue/$key/comment" -Headers $headers `
  -ContentType "application/json" -Body $comment
```

✅ **Done when:** you've created, searched, commented on and closed an issue from PowerShell. You now know
the four calls the app will use.

**Common errors**

| Error | Meaning |
|-------|---------|
| 401 Unauthorized | Wrong email/token, or the token expired |
| 403 Forbidden | Your user lacks permission in that project |
| 400 Bad Request | The JSON is wrong; the response says which field (e.g. issue type name doesn't exist) |
| 404 Not Found | Wrong site URL or issue key |
| 429 Too Many Requests | Rate limited; wait and retry (the app will do this automatically) |

---

## 10. Build the integration into Daily Job Hunter (together)

When you reach this step, tell me **"Let's build the Jira integration"**. We'll go through it the same way as
the other phases: design first, then a plan, then test-first code. Here's what to think about beforehand,
so you can decide what you want.

### 10.1 What should the app put in Jira? (your choice; pick one or more)

| Idea | When an issue is created | Why it's useful |
|------|--------------------------|-----------------|
| **Applications as issues** | Each job you APPLY to gets an issue; its status follows the application (prepared → awaiting approval → applied / needs input) | Your job hunt becomes a Jira board: a real "pipeline" |
| **Needs-you alerts** | An application needs your input, or a CAPTCHA/login blocks it | A to-do list of things only you can do |
| **Run failures as bugs** | A scheduled run fails (the Errors tab) | Errors become tracked bugs, with the traceback attached |
| **Daily summary** | After the 09:00 run | A comment with that day's shortlist |

My suggestion for learning: start with **Run failures as bugs** (small, one direction, easy to test). Then
do **Applications as issues**, which teaches status syncing.

### 10.2 What the code will look like (preview)

- `app/settings.py`: read `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_PROJECT_KEY`. Off unless all are set.
- `app/services/jira/client.py`: a small client (`create_issue`, `search`, `transition`, `comment`) using the
  `httpx` library the project already has, with retries for 429/5xx.
- `app/services/jira/sync.py`: decides what to create or update, and remembers which Jira key belongs to which
  application or run (a new table), so nothing is created twice.
- CLI: `jira-check` (like `gmail-check`) and `jira-sync`.
- Tests with a fake Jira client: no real calls in the test suite, as with Gmail.
- The token is added to log redaction, and the dashboard's Configuration page shows "Jira: set / missing"
  without ever showing the token.

---

## 11. Optional: connect Claude to your Jira

Claude can also be connected to Jira directly (the Atlassian connector), so in a chat you could say "create
a Jira issue for this bug" or "what's left in the current sprint?". This is separate from the app's own
integration in Part B. Ask me when you want to set it up; it needs you to sign in to Atlassian in your
browser and approve the access.

---

## Progress checklist

- [ ] 1. Account and site created
- [ ] 2. DJH Scrum project created
- [ ] 3. Core ideas read
- [ ] 4. Backlog filled (epics + ~10 issues)
- [ ] 5. First sprint started
- [ ] 6. One saved JQL filter
- [ ] 7. GitHub connected; a commit shows up in an issue
- [ ] 8. API token created and stored in `.env`
- [ ] 9. Issue created, searched, commented on and closed from PowerShell
- [ ] 10. Integration built with Claude
- [ ] 11. (Optional) Claude connected to Jira
