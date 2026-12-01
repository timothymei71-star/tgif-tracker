# Morning Brief task

First read common.md in this folder; its rules apply. Update ONLY the "morning" section of data.json (mode = morning, commit message "Morning brief <YYYY-MM-DD>").

- Window: from the previous market close (4:00 PM ET) to now. On Monday the window starts at Friday's close, so the weekend is rolled up.
- Get the date and time from the shell `date` command as described under Timestamps below, not from memory or the current_time tool.
- Start the data jobs yourself (GitHub's own timer runs hours late, so do not wait for it): right after cloning, write `run-requests/request.txt` containing `morning <current UTC time>`, commit it ("Run request morning") and push to main. That push starts the prices and the news/filings jobs within seconds. Then run `git pull` every 60 seconds for up to 8 minutes until prices/<today>-morning.json, filings/<today>-morning.json and news/<today>-morning.json all exist and the filings and news files have "final": true and a time after your request. Premarket prices are in the price file; read it to see which holdings are moving about 3% or more. If the push is refused or nothing appears in time, continue with whatever files exist and say so in the report footer.
- market.calendar lists today's scheduled events: earnings with times, and economic data releases (use the official feeds and company releases). Previews belong here, for example "Alphabet reports after the close". Cite an allowed source for each.
- market.driver covers what is moving markets overnight and pre-market.
- Set reportDate to today, periodStart/periodEnd to the window covered, lastUpdated and populated true (see Timestamps).
- Timestamps: never estimate or round a time. Run `TZ=America/New_York date '+%a, %b %-d, %Y, %-I:%M %p ET'` in the shell immediately before you write data.json, and use that exact output for lastUpdated (run it again if you make later edits). periodEnd is the time of the data snapshot you used: the generatedAt time in prices/<today>-morning.json (or the news file if the price file is missing), not the time you finish writing. A time later than the real clock, or earlier than the data it describes, is a mistake.
