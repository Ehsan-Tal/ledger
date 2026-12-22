# ledger

note! run.sh runs locally for quicker tests. the docker file runs the app proper

Solution to my need to mark or make a record what I watched/read/listened to/did/played/did in a way much faster than making it in Notion and much prettier than using the terminal. (posters and local networks)

This is claude's handiwork. I've made ones before, and they worked which is why I bring lots of data to it. Will have to decouple the database since in case I hand in poorly thought out instructions, or delete the data myself.

The page is separated into 4 tabs. Library contains sections for the main activity types; Tooling groups tool records into one section per subtype and keeps records without a subtype under Uncategorized. Collections contains franchises and series, and Debug contains all items. Items have major types (defines the mode of interaction) and subtypes which deal more in grouping similar attributes, e.g., movies, comics, outdoor activities. Items at their core consist of a name, a poster/representive cover art, and a date of when I last pressed it.

Settings includes an image cleanup scan for orphaned files, unused or missing image records, and pixel-identical duplicates. Select candidates individually or by category; duplicate cleanup redirects cover references to a keeper image before removing the duplicate.

Settings job logs are open by default and show timestamped, color-coded entries with per-job record and file counts.

Returning to Sections, each has Views which further discern the items on display via queries built by filters and options and sorted in ways the user can modify but that do have defaults. View 1, seeing/recently so. View 2, finished. View 3, default no filters. View 4, Lapsed. View 5, the items of View 1 that are next in line in their series. View 6, potential ones (helpful for randomized pickings).

Each item has a card to let the user modify values and take actions, like adding a sequel, making a franchise or series out of it, etc

One action a press can have depending on sections- googling "When is X coming out?".

Lots more stuff. Lots more to be done. Really have to work on defining everything with names to reduce inference and inefficient token usage. Ideally too, using the Claude Desktop app so I can cowork more effectively.

The frontend is a travesty, and several features seem easy enough to add in- and I'd rather save tokens for the annoying to implement.

It's hosted using docker and it's just very fun!
