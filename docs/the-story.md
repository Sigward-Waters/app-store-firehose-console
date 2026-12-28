# How the App Store Firehose came to be

Dec 28, 2026

## The short version

A wish for a plain list of brand-new App Store apps made by small, independent makers became a working tool and a public project in about three weeks. Three discoveries shaped it: Apple already publishes the list, the first attempt saw only about 1% of it, and a score built to spot solo developers rated nearly two in three apps as indie. The tool was built to find needles, and it found that most of the hay looks like needles.

## The spark

The starting point was a feeling more than a feature: the App Store shows what is popular and what is paid for, and almost never what is new and small. Older web communities, such as the Flash-game portals of the 2000s, let anyone browse the newest handmade things and vote them in or out before they got buried. Nothing like that exists for iPhone apps. The research notes that opened the conversation give the practical reason: judging an app means downloading it, installing it and clicking through its welcome screens.

Those notes compared the existing ways to discover new apps. Some depend on people submitting apps, some crawl the store on their own, and paid services track nearly everything. They also came with a script meant to do the whole job. The notes’ own claims about other sites were not checked in this project; they served as a map of what already existed. The gap they left was clear: nothing free, automatic and tuned for “one person made this.”

## First ah-ha: the list already exists

The script’s central idea was that Apple itself publishes a public, machine-readable list of new apps. It is a sitemap, the kind of file websites hand to search engines. That turned “build a crawler” into “read a file.” Every app that goes live appears there with no sign-up and no submission, so tiny projects with zero downloads are included. That is exactly the case the notes said other tools miss.

The first move was a one-minute test of whether the files could be reached at all. They could not: the work environment’s network rules blocked Apple’s two web addresses. Allowing them took one approval, and both answered at once. The small insight was to check the idea cheaply before building anything on it.

## Second ah-ha: the first run was a keyhole

The first run returned 464 apps, which felt like success. A look at the arithmetic said otherwise: the script reads only 8 of the roughly 750 files in Apple’s list on each run, about 1% of it. The result was plausible, which is not the same as complete. The question that exposed it was a plain one: what fraction of the whole did this actually see?

Reading every file in parallel took about two minutes and turned up roughly 140,000 app numbers that had not been seen before. The same check caught a second quiet failure. The script’s “iPad Universal” filter let through 463 of the 464 apps, because nearly every iPhone app lists iPad models. The filter removed nothing. The page now uses iPad screenshots instead, which 222 of those apps have.

## Third ah-ha: the newest apps can be found without dates

Apple’s list has no dates, yet the request was “fill the gap from then till now.” The way through was to notice that app numbers are handed out in rising order, so the biggest number not yet seen belongs to the newest app. Looking up only the numbers above the largest one from the last pull found the new apps and skipped about 200,000 older ones. That gave 3,561 new apps on 7 December and 48,980 more on 28 December, covering releases from 7 to 28 December.

This is an inference that the data supports, not a rule Apple states. The release dates seen so far line up with the numbers, but an app with an old number that launched late would be missed, and how many is unknown. The list itself also keeps changing: it held 709 files on 7 December and 900 on 28 December.

## The surprise: most apps look like indie apps

The tool gives every app a 0 to 100 score for signs of a one-person maker: a personal name as publisher, an indie-style bundle name, its own website, a price paid up front, a small download. Across all 53,005 apps looked up, the results were:

- 37,596 apps (71%) have a publisher name that reads like a person.
- 33,596 apps (63%) scored 70 or higher.
- 5,683 apps (11%) are paid up front.

A score meant to pick out a few makers from the crowd rated most of the crowd as makers. Many real small studios and individuals do publish under a personal name, so the rule is not wrong, only too generous to sort with. The plain filters turned out to cut deeper: paid up front, has a website, small download, release date. The score is still shown, and it is confident; it has also never met any of these people.

A second surprise was volume. The 28 December pull found about 2,300 new apps a day on average (48,980 over 21 days), well below the roughly 6,000 a day quoted in the original notes. The reason is not known. One candidate is that some app numbers return nothing from the US store.

## What is established, inferred and unknown

**Established (seen directly in this project)**

- Apple’s new-app list is public and needs no sign-up; on 28 December it held about 900 files and roughly 176,000 app numbers.
- 53,005 apps were looked up across three pulls: 464 on 5 December, 3,561 on 7 December and 48,980 on 28 December.
- The original script read about 1% of the list per run, and its iPad filter matched 463 of 464 apps.

**Inferred (supported by the data, not proven)**

- App numbers rise with time, so the highest unseen numbers are the newest apps.
- Numbers that return nothing are probably apps not sold in the US store. Between 1 in 8 and 1 in 4 returned nothing, depending on the run.
- The score is generous because personal names are common among small publishers.

**Unknown**

- How many late-launching apps with older numbers were missed.
- Why about 2,300 new apps a day appeared, against roughly 6,000 quoted in the notes.
- Whether the notes’ claims about other discovery sites are true; they were not checked.
- Which apps were hidden on the page. Those choices are saved only in the browser that made them, so the project cannot see them.

## From script to poster to public post

Once the numbers were honest, the tool was given a face. A supplied engraving, with an ink-black ground, gold outlines, a profile, a sun and banded windows, set the look for a poster-style page. Every texture on it is drawn in code, and the real figures sit in the black gaps between the bands. The work was saved to a public repository, [app-store-firehose-console](https://github.com/Sigward-Waters/app-store-firehose-console), with the scripts for a full scan and a seven-post build-in-public thread to go with it.

Three things stay open: filling in November, which is still thin; running the tool on a schedule so the feed updates itself; and keeping a copy of the database, which exists only on the temporary machine used for the work.

The smallest next step is to post the first message of the thread with a screenshot of the poster. Everything else can wait.
