# A 30-day outreach plan for Duckpad

Start with analysts who prepare monthly reports from CSV or Parquet and have to explain a number to a colleague. Give them one question they can answer with Duckpad. **Which orders make up the South region’s share of revenue?** A SQL user can reproduce the answer locally, show it to a teammate and adapt the example to their own report.

On November 30, 2026, the public repository had 298 stars, 10 forks and zero open issues labeled `good first issue`. The README already asks readers to star the project. The Docker image, Python package, captioned videos, quickstart and contributor guide are already available. Spend the first week making the demo easier to share and giving interested people something specific to contribute. Budget roughly three hours a week for one maintainer. [Repository](https://github.com/hugues31/duckpad) · [Northstar tour](EXAMPLE.md)

## Week 1 · Make the first five minutes count

1. **Today, 20 minutes.** Record the starting counts in the weekly log below. In the GitHub repository’s About settings, use “Build visual DuckDB pipelines in SQL or Python and trace a result cell back to the rows behind it.” Keep the existing topics and website link. In Settings → Social preview, upload a 1280 × 640 crop of the lineage screenshot with the selected value and contributing rows legible. Paste the repo link into an unpublished post and check the card at phone size. [Source image](images/readme-lineage.png) · [GitHub social preview settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/customizing-your-repositorys-social-media-preview)
2. **Tomorrow, 45 minutes.** Use the existing Northstar recording for the setup, then capture the final clicks on the current release. Cut the result to 30 seconds and add captions. Open on South’s `net_share`, pull back to **Regional revenue → Data → report**, then open **Show the 27 values** and follow one order. End with “Try this on your machine” and a link to the tour. Watch it muted on a phone. Keep the 27 values and the name of the source readable. [Recording](../website/public/demos/northstar.webm) · [Steps and expected result](EXAMPLE.md)
3. **Before sharing widely, 3 × 15 minutes.** Invite three SQL or spreadsheet users individually. Give each the public README and ask them to do one thing. “Find a source order behind South’s revenue share. Tell me the first click you had to guess.” Time from opening the README to finding an order. Note OS, install route and first obstacle. If two people stop at the same step, fix that instruction and retest with one fresh reader.

## Week 2 · Turn a curious visitor into a contributor

Open two small public issues that a newcomer can finish independently. Confirm each gap on the current release first. Put the file, expected result and a way to check it in the issue body. Label both `good first issue`, link the open list under **Contributing** in the README and set aside 15 minutes on weekdays to answer or review.

| Suggested issue title | Starting point | What a reviewer can verify |
| --- | --- | --- |
| Make the three-order CSV downloadable | Copy the inline fixture from [Use your own data](YOUR_DATA.md) into a sample file and link it beside the snippet. | A reader can download the file, run the documented import and see IDs 001, 002 and 003 after choosing VARCHAR. |
| Add a quickstart exercise for changing a report | Extend the [quickstart](QUICKSTART.md) with one new paid order of 20 for Europe. | A reader can fork the repo, run the edited example and see Europe’s paid revenue rise from 150 to 170. Keep the original walkthrough reproducible. |

Invite one tester who finished Northstar to pick an issue. Ask them to comment before starting, fork the repo, make one change on a branch and open a draft PR. Link the [contributor guide](../CONTRIBUTING.md) in your reply. For someone who wants to share an independent fork, suggest replacing the orders with synthetic data from their field and adding a screenshot plus the expected total to their README. Offer to link the public example, with permission, in the next release notes.

## Week 3 · Put the example where people already look

| When and where | What to send | What to look for |
| --- | --- | --- |
| Monday · LinkedIn, from the maintainer’s account | Upload the short clip with captions. Open with the question a reader might get from finance. “Which orders went into South’s share of revenue? Here’s the path from one cell to 27 amounts in Duckpad.” Link the tour and ask which number readers have to explain at work. | Answer specific questions that day. Ask willing respondents to try the same path and tell you where they stopped. |
| Wednesday · Awesome DuckDB | Search the list and pending PRs for Duckpad. If absent, propose one entry at the end of **ETL, Pipelines & Orchestration → Free & Open Source**. Use a factual description such as “Duckpad builds visual SQL and Python pipelines on DuckDB and traces supported result cells to their source rows.” Link the repository and disclose maintainership in the PR. | Record the submission once, respond to the curator and check referral traffic after inclusion. [Directory contribution rules](https://github.com/davidgasquez/awesome-duckdb/blob/main/CONTRIBUTING.md) |
| Friday · A newsletter that has already covered Duckpad | Rami’s Data Newsletter featured Duckpad in issue 112. Send one follow-up when you have a reader’s reproducible example. Thank the editor for the original coverage, describe what the reader learned in two sentences and offer the captioned clip and a public link. | Ask whether that example fits a future issue. Save the published link if the editor uses it. |

## Week 4 · Decide what deserves a second month

Ask one tester for permission to publish a short case study. Include their original question, a synthetic input, a screenshot of the answer and instructions to reproduce it. Give the author a link they can share and credit their fork or PR. If nobody has tried their own data yet, spend that hour working through a CSV with a volunteer and record the first point of friction.

Every Friday, add one row to a maintainer’s log. Take traffic figures from **Insights → Traffic** for the same rolling 14-day window each time. Those windows overlap. Use total counts at the start and end to calculate net stars and forks. For tries, count people who voluntarily report reaching a source row. For mentions, save one URL per independent author or publication. [GitHub traffic definitions](https://docs.github.com/en/repositories/viewing-activity-and-data-for-your-repository/viewing-traffic-to-a-repository)

| Week ending | Channel and post URL | 14-day unique visitors / top referrer | Total stars / forks | Confirmed tries | First-time external PR authors | Independent mentions |
| --- | --- | --- | --- | --- | --- | --- |
| Before first post | — | Copy from Insights | Refresh both counts | 0 in this experiment | 0 in this experiment | 0 in this experiment |

Use **five confirmed tries, one first-time external PR and two independent mentions** as first-month targets. At day 30, repeat the channel that produced the most confirmed tries per hour spent. If traffic rose and fewer than two people finished the example, spend the next week on the observed install or tour obstacle. If five people finished and nobody picked an issue, sit with one tester as they choose a task and open a draft PR. Record what held them back.
