# FBISE Drive sender (standalone)

Crawls ONLY https://studyplusplus.com/fbise, collects the public Google Drive files linked there and
sends them in small batches to this project's own Apps Script, which copies each file into
**your** Google Drive, organised like this:

    Auto Downloads /
        FBISE 9th Class Computer Science Notes
        FBISE 9th Class Computer Science MCQs
        FBISE 9th Class Computer Science Book
        FBISE 10th Class Physics Notes
        ...

PDFs are copied as PDFs. Google Docs/Slides/Sheets stay Google Docs/Slides/Sheets (download them from Drive as PDF if needed).
Private files are skipped, never bypassed. Runs on GitHub Actions every 5 hours and resumes where it stopped.

## Setup (once)
1. Sign in to the Google account whose Drive should hold the files. Create a Google Sheet named "Downloaded List (FBISE)".
2. In the Sheet: Extensions -> Apps Script. Paste the whole of `Code.gs`.
3. Project Settings -> Script Properties -> add `TOKEN` = a long random secret.
4. Select the function `authorize` and click Run. Accept ALL permissions (Drive + Sheets).
5. Deploy -> New deployment -> Web app. Execute as: **Me**. Who has access: **Anyone**. Copy the Web app URL.
6. Create a new GitHub repo, upload this folder's contents, then Settings -> Secrets and variables -> Actions, add:
   - `APPS_SCRIPT_URL` = the Web app URL
   - `APPS_SCRIPT_TOKEN` = the same TOKEN as step 3
7. Actions tab -> "Drive ID sender (FBISE)" -> Run workflow once by hand. After that it runs by itself.

## If you see "Access denied: DriveApp"
The script isn't authorized yet. Run `authorize()` again, then Deploy -> Manage deployments -> Edit -> Version: **New version** -> Deploy.
Any time you edit `Code.gs`, redeploy a New version.

## Files
- `crawl_state.json`, `ids.json`, `report.md` are created and auto-committed by the workflow (progress + report).
- To change speed edit `IDS_PER_RUN` / `CRAWL_SECONDS` in the workflow file.
- Classes seeded for the crawl: 5 to 12 (`BOARDS` in `headless_sender.py`); other links are still followed automatically.
