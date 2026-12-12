# Charity Sources

Checked **2026-12-12** by fetching each URL (browser user-agent) and comparing the HTML `<title>`.
No organization has authorized VEILCARE to process donations → all real entries are **informational listings**.
No logos are used. Descriptions are short factual summaries written by us, not copied text.

| Listing | Source URL | Result | Status |
|---|---|---|---|
| UNICEF WASH | https://www.unicef.org/water-sanitation-and-hygiene-wash | 200, "Water, sanitation and hygiene \| UNICEF" | Official source verified |
| UNICEF in Emergencies | https://www.unicef.org/emergencies | 200, "UNICEF in emergencies \| UNICEF" | Official source verified |
| UNICEF Kazakhstan | https://www.unicef.org/kazakhstan/en | 200, "UNICEF Kazakhstan" | Official source verified |
| UNICEF donate/act | https://www.unicef.org/take-action | 200, "Take action \| UNICEF" | Used as official donation link |
| WHO Health Emergencies | https://www.who.int/emergencies/overview | 200 (title empty — JS page) | Official source verified (URL on who.int) |
| WHO Foundation (WHO donations) | https://www.who.foundation/ | 200, "…\| WHO Foundation" | Used as official donation link |
| UNHCR Ukraine Emergency | https://www.unhcr.org/emergencies/ukraine-emergency | **403** (bot protection) | **Source check pending** |
| UNHCR Sudan Emergency | https://www.unhcr.org/emergencies/sudan-emergency | **403** | **Source check pending** |
| UNHCR donate | https://donate.unhcr.org/ | 200 → /int/en/general | Used as official donation link |
| charity: water — Our Work | https://www.charitywater.org/our-work | 200, "Our Work \| charity: water" | Official source verified |
| charity: water donate | https://www.charitywater.org/donate | 200 | Official donation link |
| Water.org WaterCredit | https://water.org/solutions/watercredit/ | 200, "WaterCredit Initiative…" | Official source verified |
| Water.org donate | https://water.org/donate/ | 200 | Official donation link |
| Kazakhstan Red Crescent | https://redcrescent.kz/ | 200 → /ru, Russian title | Official source verified; no donation page confirmed |
| WHO Kazakhstan | https://www.who.int/europe/countries/kazakhstan | **404** | Not listed |
| IFRC directory (KZ) | https://www.ifrc.org/national-societies-directory/kazakhstan | **403** (challenge page) | Not used |

## Manual verification TODO
- Open the two UNHCR emergency pages in a normal browser; if they load, update `source_status` to `official_source_verified` in `backend/app/seed_data.py` and re-seed (delete `backend/.data/veilcare.db`).
- Record `source_published_at` where pages show a date.
- Find the Kazakhstan Red Crescent's official donation page, if any.

## Status vocabulary
Official source verified · Organization verified · Partner authorized · Informational listing · Demonstration only.
Demonstration campaigns are fictional, prefixed `[DEMO]`, contain no people, and accept only TAZ or simulations.
