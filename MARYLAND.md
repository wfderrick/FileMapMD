# Maryland county directory

Open **Properties → County directory** in the operator console. The [live directory](http://127.0.0.1:8765/#county/calvert) uses local snapshots. The [sample directory](http://127.0.0.1:8765/demo/#county/calvert) contains four fictional Calvert records and never contacts Maryland. Try **Heron Reach lot 14 block B** in the sample.

FileMapMD can download, search, and plot public property data for all 24 Maryland jurisdictions: Allegany, Anne Arundel, Baltimore County, Baltimore City, Calvert, Caroline, Carroll, Cecil, Charles, Dorchester, Frederick, Garrett, Harford, Howard, Kent, Montgomery, Prince George's, Queen Anne's, St. Mary's, Somerset, Talbot, Washington, Wicomico, and Worcester.

The older `#calvert` links still open the Calvert directory. Prefer `#county/{slug}` for any jurisdiction.

## Search and review

- Pick a jurisdiction from the county menu. Use a street name or address, a district and account such as `01-000012`, or a full tax account with the county prefix. A complete numeric account opens an exact search.
- Combine a subdivision name with **lot 5**, **block B**, **section 8** or **plat 6**. Labeled numbers match as phrases. Search includes legal descriptions and common abbreviations such as LT, BLK and SEC. Other words allow prefix matches.
- Review the address, unit, tax account and original legal text. The subdivision code is distinct from a verified subdivision name. Where available, the directory displays coordinates and acreage. The importer uses acres for A and divides square feet by 43,560 for S. Missing or unsupported measurements stay blank. Use the project survey to establish boundaries and dimensions.
- Company records match by tax account, including common formatting variants, on records marked with that county or a blank county and MD, Maryland or blank state. Verify unmatched company records for missing county or account information. Multiple matches remain separate. Counts reflect assigned documents and distinct nonblank project numbers.
- **Add to properties** saves the tax account, address, available lot, block and section, plus an optional subdivision name you confirm. The directory keeps the legal description and reference data separate. Review the saved property, rescan the relevant sources, then check **Match review**. Public accounts alone never create company assignments.

On **Map**, open **Layers & Counties** to download or refresh a jurisdiction, then turn on **Lots** when zoomed in to see parcel outlines.

## Refresh public records

Use **Download directory** for the first snapshot of the selected county and **Refresh directory** thereafter. The console must remain running. Searches use the last successful snapshot during a refresh. Cancellation takes effect between batches. If the network fails, the dataset changes mid-refresh or validation fails, the prior snapshot remains available. The display shows the last successful download and the portal dataset update date.

The worker requests only fixed public fields from the [Maryland Open Data assessments dataset](https://opendata.maryland.gov/Business-and-Economy/Maryland-Real-Property-Assessments_Hidden-Property/ed4q-f8tm). Directory searches never leave the console. No owner names, company files or project details are requested or sent. The snapshot includes records without street addresses. Some details exist only in the legal description.

To refresh from the command line in the repository, use the console's data directory. `--county` defaults to `calvert`. Pass another slug to refresh a different jurisdiction.

```powershell
python -B maryland.py --refresh
python -B maryland.py --refresh --county frederick
```

Each jurisdiction is stored as `{slug}-directory.sqlite3` inside the local FileMapMD data directory, for example `calvert-directory.sqlite3` or `baltimore-city-directory.sqlite3`. For a custom directory pass `--data-dir "D:\FileMapMDData"` or set `FILEMAPMD_DATA_DIR`. Both SQLite and PostgreSQL catalogs use this independent local cache. Each operator host needs its own copy. Refresh on the operator host after a migration. Keep databases on local disk. Refreshes never edit company properties, source files or document links.

## Look up a single Calvert account online

Single-account lookup remains available for Calvert County. From the local operator console, choose **Properties → Add property → Look up a Calvert County account**. Enter the tax district and account, review the returned fields, and select **Add property** to save. Cancel leaves the library unchanged. The sample library disables live lookups. FileMapMD sends only an explicit lookup to Maryland, never company folder paths. Some environments require outbound HTTPS access or may limit requests.

For other counties, download that county directory and use **Add to properties**, or add the property by hand.

### Single account command line

Use this optional command when you know a Calvert tax district and account number. It requests one account from [Maryland Open Data’s real property assessments](https://opendata.maryland.gov/Business-and-Economy/Maryland-Real-Property-Assessments-Hidden-Property/ed4q-f8tm). The command sends the district and account to the Maryland portal over HTTPS. It sends no filenames or project details.

Replace `DD` and `AAAAAA` below with the two-digit district and six-digit account, including leading zeros. You can also enter the county prefix `05`, as in `05-DD-AAAAAA`. See [Maryland SDAT’s account number guide](https://dat.maryland.gov/property-assessments/real-property-assessment-information/property-owner-information).

```powershell
python calvert.py --account DD-AAAAAA
```

Preview confirms an exact county, district and account match and reports which address fields are available. It leaves your library untouched. To add that property, run the same command with `--apply`.

```powershell
python calvert.py --account DD-AAAAAA --apply
```

Use the same data directory or PostgreSQL settings as the main application. The command checks existing Maryland records marked **Calvert** or **Calvert County** and skips matching tax accounts, preserving edits. Run one import at a time. Check records with a missing county manually first.

The new property stores the district and account in **Parcel ID**, plus the street address, city and ZIP when supplied by the portal. The tax account is distinct from a plat lot number. No owner names are requested. Review the new property and rescan the relevant sources to generate document suggestions. Accept or dismiss them individually.

The [Socrata API](https://dev.socrata.com/consumers/getting-started.html) endpoint is `https://opendata.maryland.gov/resource/ed4q-f8tm.json`. The single-account tool requests six fields. A missing, ambiguous or mismatched response stops the import.

See [CALVERT.md](CALVERT.md) for the Calvert-only lookup notes that older links still open.
