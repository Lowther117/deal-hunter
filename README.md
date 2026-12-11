# Deal Hunter — desktop app

> **Where things are.** The files you double-click are here at the top. The program itself is in the `app` folder, and anything built lands in `app/dist`. Commands and file names mentioned below are run from, or found in, the `app` folder.

Finds **working** items priced well under what they normally go for, on eBay UK and a
dozen UK shops that sell used and refurbished stock, and shows them in a proper app
window on your Mac and your Windows PC.

It was called eBay Deal Hunter until version 2.8. It stopped being only about eBay a
while ago, so the name has caught up. Nothing is lost in the change: see
[Where things live](#where-things-live).

- **UK only, always** — no import duty, VAT handling or customs fees, ever
- **Condition-aware** — broken, parts-only, iCloud-locked and "case only" listings
  never reach you
- Scores a find against **live eBay listings of its own model** where the title names
  one (a T480 against T480s, LEGO 11376 against 11376s), and otherwise against the
  **market average** for the whole watch, pooled from eBay, CeX, Cash Converters,
  Cash Generator and the refurbishers. The **low and high** of the sample are on
  every row
- **Price history**: what each listing's own price has done, the cheapest the same
  model has been seen at, and how the model's market price has moved since the app
  started tracking it
- **68 watches across 17 categories** — tech, games, home, garden, sport, music, watches,
  collectables and the car — each switchable on or off from the app
- **Twelve searchable sources that work today**: eBay Buy It Now, eBay Refurbished,
  eBay auctions ending soon, CeX, Cash Converters, Cash Generator, Reboxed, Hoxton
  Macs, UR, Stock Must Go, The iOutlet and Harrison Cameras (used) — plus **any other
  Shopify or WooCommerce shop** you add by its web address. Back Market and
  musicMagpie are still in the app but switched off: both now turn the app away
  (see [section 6](#6-other-sites))
- **Two deal feeds** on their own tab: HotUKDeals, which now includes its Amazon
  Resale feed, and r/hardwareswapuk, matched against your watches
- **Ten one-click links** per watch: Vinted, Gumtree, Facebook Marketplace and Amazon
  Resale, which can't be searched, plus the same search on eBay, CeX, Back Market,
  musicMagpie and Cash Converters
- **No Amazon search**, and there won't be one: Amazon's product API is only for
  affiliates with steady sales. The honest details are in section 6
- The engine is pure Python standard library — no database server, no cloud, nothing
  leaves your machine except the searches themselves

---

## Quick start (5 minutes, no build)

You can run it as a script right now on either machine - double-click
**`run.command`** (Mac) or **`run.bat`** (Windows), which set up their own
`.venv` the first time, or from a terminal:

```bash
python3 app.py
```

The window opens, and **Load demo data** on the Settings tab fills it with examples so
you can see how it works before doing anything else. Demo market prices are marked
as demo and never used to score a real scan; **Clear all saved listings** removes
them along with the demo listings.

To make it a real double-clickable app, see *Building* below.

---

## Which file do I use?

| File | Windows | Mac | What it is |
|---|---|---|---|
| `build-exe.bat` | double-click | — | Builds `app\dist\Deal Hunter.exe`. Finds or installs Python, then does everything else |
| `build-app.command` | — | double-click | Builds `app/dist/Deal Hunter.app`. Needs a Homebrew or python.org Python |
| `app\dist\Deal Hunter.exe` / `app/dist/Deal Hunter.app` | double-click | double-click | The finished app. Drag the .app to Applications if you like |
| `run.bat` / `run.command` | double-click | double-click | Run from source, no build. Sets up its own `.venv` the first time (installing Python on Windows if needed) |
| `app.py` | `python app.py` | `python3 app.py` | The same, from a terminal with your own Python. Same window, same everything |
| `app.py --browser` | `python app.py --browser` | `python3 app.py --browser` | Same, but in a browser tab. A **Quit** button appears in the toolbar, since there is no window to close |
| `app.py --scan` / `--list` | `python app.py --scan` | `python3 app.py --scan` | Terminal only: scan once and exit, or print every watch. `--demo` fakes the results |
| `app.py selftest` | `"app\dist\Deal Hunter.exe" selftest` | `"app/dist/Deal Hunter.app/Contents/MacOS/Deal Hunter" selftest` | What this build can and cannot do; writes `dealhunter-selftest.txt`. The build scripts run it for you |
| `tools/make_preview.py` | `python tools\make_preview.py` | `python3 tools/make_preview.py` | One read-only HTML file of the current findings, to look at on another device. Same as **Save snapshot** in the app; lands in your *Save to* folder (Downloads by default) |
| `tools/make_icons.py` | run by `build-exe.bat` | run by `build-app.command` | Draws the icon. Needs Pillow; nothing to run by hand |
| `tools/ensure_python.ps1` | run by `build-exe.bat` and `run.bat` | — | Finds a real Python or installs one. Nothing to run by hand |
| `dealhunter.spec` | read by `build-exe.bat` | read by `build-app.command` | The PyInstaller definition of the build - the single build definition, deliberately tracked in git. Not run directly |
| `requirements.txt` | `pip install -r requirements.txt` | `pip3 install -r requirements.txt` | Only for the native window (pywebview) and the icon (Pillow). The engine needs nothing |

---

## 1. Get your free eBay API keys

1. Go to <https://developer.ebay.com> and sign in with your normal eBay account.
2. Join the eBay Developers Program — free, individual account is fine.
3. Open **Application Keysets**.
4. Copy the **App ID (Client ID)** and **Cert ID (Client Secret)** from the
   **Production** keyset. Not Sandbox — Sandbox keys return an empty world.
5. In the app: **Settings → eBay API keys → Save keys**.

No approval wait, no cost. eBay allows 5,000 searches a day on these keys. A full scan
with everything on costs about 120 of them, and the app counts what it spends so
automatic scanning cannot reach the limit (see *Rate limited* under Troubleshooting).

The shops need no keys at all. Without eBay keys the app still scans them, the eBay
sources are skipped, and the market price is worked out from the shops alone (see
*How the market price is worked out*). Adding the keys brings eBay's much larger
sample into it.

---

## 2. Building the real app

One file to double-click on each machine. Both do the whole job — find or install a
Python, set up a build environment, install what is needed, draw the icon, run
PyInstaller against `dealhunter.spec`, then test what came out before telling you it
worked.

### On the Mac

Double-click **`build-app.command`** in Finder, or run `./build-app.command` in
Terminal. Produces **`app/dist/Deal Hunter.app`** — drag it to Applications.

The script clears extended attributes and ad-hoc signs the finished app. Without that
step a locally built app is killed the moment you open it on Apple silicon, so this is
not a stage to skip by running PyInstaller by hand.

First launch, macOS will still refuse it once because it isn't signed with a paid
developer certificate (£79/year). Get past it: **right-click the app → Open → Open**,
or System Settings → Privacy & Security → *Open Anyway*. After that it opens normally
forever.

It needs a Homebrew or python.org Python. Apple's `/usr/bin/python3` cannot be packaged
into an app that actually opens, so the script refuses it by name and, if that is all
the Mac has, installs one with Homebrew (installing Homebrew first if needed — that step
asks for your password once). If yours lives somewhere unusual, point the script at it:

```bash
DEALHUNTER_BUILD_PYTHON=/path/to/python3 ./build-app.command
```

### On the Windows PC

Double-click **`build-exe.bat`**. Produces **`app\dist\Deal Hunter.exe`** — a single file,
no installer. Right-click → Pin to Start if you want it handy.

Python is arranged automatically here: if the script cannot find a working one it
installs it for you (winget first, python.org directly when winget is unwell) — no
manual steps. First launch, SmartScreen will show *"Windows protected your PC"* for the
same unsigned reason. Click **More info → Run anyway**, once.

### When a build goes wrong

- Everything is logged to **`build-mac-log.txt`** / **`build-win-log.txt`** in the `app` folder
- The built app runs its own self-test at the end and writes
  **`app/dist/dealhunter-selftest.txt`** — Python version, whether the native window
  backend is usable, where the data folder is and whether it can be written to
- If the app ever fails while starting up it leaves **`dealhunter-crash.log`** beside
  itself instead of closing silently

A packaged app has no console, so those three files are the whole story when something
misbehaves — the build scripts say PROBLEMS FOUND rather than pretending a bad build
was a good one. `dealhunter.spec` stays the single definition of what gets built; the
two scripts only arrange a Python, the dependencies and the signing around it.

---

## 3. Using it

**Deals** — everything found, best discount first. Filter by category, by watch, by
site, or search. Click any row to open that listing in your browser. Under the
market price each row says what it was compared with: the model's name (click it
for eBay's page of what that model has actually **sold** for) or *whole watch*.

**Feeds** — HotUKDeals posts and r/hardwareswapuk sales that match a watch **and
are under the market price** by at least 10% (`feed_min_discount_pct` in
config.json). A post that is over market, or that has no market price to judge it
by, is not shown; until 2.9 every matching post was. Kept apart from Deals on
purpose: a HotUKDeals price is a new item from a shop, not the used market, and a
Reddit post is a private person with no buyer protection. A post whose merchant is
not in the UK (Amazon Germany, AliExpress and the like) is dropped.

**Price history on a row** (both tabs):

- under **Total**, *↓ £11 since 5 Dec* when the listing's own price has changed
  since the app first saw it (hover for each price), and *lowest £50, 11 Dec* — the
  cheapest the app has recorded another listing of the same model at, under the
  same watch. A row that beats at least three earlier ones is tagged **lowest seen**.
- under **Market price**, a small line: the model's market price each time it was
  sampled. Hover for its low, high and dates.

All of it is recorded by the app as it scans, so it starts empty and fills in. There
is no history from before the app first saw a thing.

**Watches** — every watch with a toggle, a price cap, a minimum discount and a
condition setting. Changes save immediately. **Scan** runs just that one.
**Specs & words…** opens the spec filters for that watch: brands (any of), CPU
families (any of), minimum RAM and storage in GB, the must-include and must-not-include
word lists, and what to do when a listing doesn't state a spec — keep it with a
*spec unclear* flag (default) or drop it. RAM and storage are read off eBay titles
("16GB RAM 512GB SSD", "8GB/256GB", "RAM: 16GB"); CeX states them as attributes, so
nothing is guessed there. Brand and CPU match whole words in the title or CeX's own
brand and CPU fields. The market price is narrowed the same way, so a 16GB watch is
compared against 16GB machines. Each deal row shows the specs it was read as having.
**Search other sites…** opens the same hunt on Back Market, CeX, musicMagpie, Amazon
Resale, Cash Converters, Vinted, Gumtree or Facebook Marketplace.

**Settings** — API keys, which sites to search, scan interval, condition strictness,
seller quality floor, where saved files go (**Save to** — your Downloads folder unless
you pick another, with **Browse…** in the app window), a live activity log, and
**Save snapshot**, which writes a read-only HTML copy of the dashboard there.

**Scan now** runs everything switched on. **Auto** keeps scanning on the interval for
as long as the app is open - or less often than that if the interval would use up eBay's
daily allowance. The window uses the Phosphor glass theme by default (the same
look as the website); the theme button in the toolbar (or **Ctrl+D**) cycles Glass →
Phosphor → Dark → Light, and the choice is remembered in `config.json` as `theme`.

### How the market price is worked out

There are two market prices, and the **Market price** column says which a row got.

**The model's own price** (2.9, needs eBay API keys). An average for a whole watch
is a blunt yardstick: next to the average of every "laptop i5" there is, a
six-year-old model at its normal price looks like a bargain. So the app reads the
model out of the title ("Lenovo T480", "RTX 3060 Ti", "LEGO 11376") and asks eBay
for live Buy It Now listings of that one model — by eBay's own product id when the
listing carries one, otherwise by brand, model and the words of the watch's query
the listing matched. The sample is cleaned exactly as below (and must name the same
model, with the same RAM and storage when enough of it says), then averaged the
same way. The row shows the model's name under the price.

- Each lookup is one eBay call from the same daily allowance. A scan makes at most
  40 (`model_lookups_per_scan`), five per source per watch, best-looking finds
  first. A sample is reused for 48 hours (`model_price_max_age_hours`), so the
  first few scans do most of the asking.
- A title that names no model (a guitar, a tent), or a model with fewer than five
  clean comparables, falls back to the watch's average and says *whole watch*.
- A find that passed on the watch's average and turns out to be ordinary for its
  model is taken off the table.
- `"model_pricing": false` in config.json switches all of this off.

**The watch's average.** One number per watch, used when there is no model price.
The **low – high** of the sample is underneath; hover it for how many listings it
came from and which sources.

1. **Sample.** The watch's *market baseline query* (the ordinary name for the thing,
   editable on the Watches tab) is searched on every source ticked under
   **Settings → Market price**: eBay Buy It Now (when API keys are saved), CeX,
   Cash Converters, Cash Generator and the refurbishers. The bargain cap is ignored, because
   the going rate sits well above what is being hunted: the window is £1 up to twenty
   times the cap on eBay and four times the cap in the shops. CeX is sampled on its
   sell price for every matching box, in stock or not.
2. **Clean.** The same gates as the hunt: UK only, nothing broken or parts-only, none
   of the "not actually the item" words, the watch's required words and spec filters.
   Shop results must also *name the thing*: every word of one of the watch's search
   alternatives, or of its baseline query, has to be in the listing's name or brand.
   The shops' own searches are loose — CeX answers "ray-ban" with "Sport Band" watch
   straps and *Band of Brothers* — so without this their junk sets the price.
3. **Pool and trim.** All the prices go into one list. Anything under a quarter or
   over four times the middle of it is dropped (a charger, a job lot), then the top
   and bottom tenth are trimmed off (ten or more listings only).
4. **Average, low, high.** The average of what is left is the market price (under
   ten listings, where nothing can be trimmed, the middle price - the median - is
   used instead, so one odd listing can't drag it); the cheapest and dearest of what
   is left are the low and high.

The hunt applies the same two rules to what the shops and feeds return. A result that
doesn't name what the watch searches for is dropped ("not what was searched for" in
the Activity log), and so is one priced under a quarter of the market average ("priced
too far under market to be the item") — that is a strap, a case or a cable, not a
bargain. Only eBay auctions (a bid is not a final price) keep the **check carefully**
flag instead. A listing belongs
to the first watch that finds it; a second watch matching it no longer rewrites its
market price.

At least five clean comparables are needed (`market_min_sample`), otherwise the find
is listed with no discount figure. The price is kept for 12 hours
(`baseline_max_age_hours`) and changing the market sources re-samples everything on
the next scan. The market sources are separate from **Where to search**: CeX can set
the price without its stock filling the table, and the other way round.

Two things to know. These are **asking** prices, not sold prices. eBay's Browse API,
the one these keys are for, only returns live listings; sold prices are in a
separate API (Marketplace Insights) that eBay only opens to approved business
partners. Asking prices run above what things sell for, because the overpriced
ones are the ones still listed. That is why the model name on a row is a link:
it opens eBay's own sold-listings page for that model, which anyone can read in a
browser. And shop prices (tested, warrantied) sit
above private sales, so with shops in the pool the average runs a little higher than
an eBay-only one would; untick them under Market price if you want it strict.

### What it watches

68 watches across 17 categories, 39 on out of the box. `python3 app.py --list` prints
the lot with their current state. A newer version's watches are added to an existing
install automatically (your own settings on the old ones are untouched) — the activity
log says which arrived.

| Category | Watches |
|---|---|
| **Laptops** | Laptops - any brand · MacBook (Apple) · ThinkPad · Dell business laptops · Gaming laptops *(off)* · Surface & 2-in-1s *(off)* |
| **Audio** | Headphones - premium · Earbuds · Hi-fi separates *(off)* · Speakers - portable & smart · Soundbars · Turntables & hi-fi kit *(off)* · DACs & headphone amps *(off)* |
| **Storage** | SSDs · Hard drives - desktop & NAS · NAS & external drives · Memory & RAM *(off)* |
| **PC components** | Graphics cards · Mini PCs & SFF desktops · CPUs · Desktop PCs *(off)* · Raspberry Pi & SBCs · Servers & homelab *(off)* |
| **Displays** | Monitors · Keyboards & mice *(off)* · TVs *(off)* · Projectors *(off)* |
| **Phones & tablets** | iPads & tablets · Phones *(off)* · Smartwatches & fitness · E-readers |
| **Networking** | Networking gear · Smart home |
| **Tools** | Cordless power tools · Hand & garden tools *(off)* · Nail guns & compressors · Laser levels & measuring · Socket sets & car tools |
| **Cameras** | Cameras & lenses *(off)* · Retro & handheld gaming *(off)* · Dashcams & action cams · Drones *(off)* |
| **Home tech** | Robot vacuums · Coffee machines *(off)* |
| **Games & media** | Consoles - PS5, Xbox, Switch · Controllers & accessories · Games - Switch & PS5 *(off)* · LEGO sets · Board games *(off)* |
| **Home & garden** | Vacuums - Dyson & Shark · Air fryers & kitchen · Stand mixers & coffee grinders · Pressure washers & mowers · Heaters & dehumidifiers · Office chairs & desks *(off)* |
| **Sport & outdoors** | Bikes *(off)* · E-scooters & e-bikes *(off)* · Gym & fitness kit · Camping & hiking · Golf clubs *(off)* |
| **Music** | Guitars *(off)* · Keyboards & pianos *(off)* · DJ & studio kit *(off)* |
| **Watches & fashion** | Watches - Seiko, Casio, Tissot · Trainers *(off)* · Sunglasses *(off)* |
| **Collectables** | Pokemon & trading cards *(off)* |
| **Car** | Roof boxes & car kit |

Things are off by default for a reason, and each carries a `note` saying why — TVs and
turntables because postage kills them, Phones, Trainers and Sunglasses because of the
scam and replica rate, Bikes because stolen ones are common, Servers because they're
loud and thirsty. The **Trainers** watch has a shoe size baked into its query — change
it under *Specs & words…*, where the search query itself is editable. Two were added with the panelling in mind: a second-hand brad
nailer pays for itself, and a green-beam laser level is worth having (red beams are
excluded — you can't see them indoors).

The two machines don't share anything — each keeps its own watches, database and keys.
That's usually what you want; if not, copy `config.json` between the data folders shown
at the bottom of Settings.

---

## 4. How it decides something is broken

The part that makes it usable rather than a firehose of smashed screens. Three gates:

1. **eBay's own condition field.** *For parts or not working* is rejected outright.
2. **Title blocklist**, whole-word matched, in three families:
   - dead or dying — *spares, faulty, cracked, no power, water damage, untested, as is*
   - locked and useless — *iCloud locked, activation lock, MDM locked, network locked*
   - not actually the item — *screen only, top case, logic board, empty box, replica*
3. **Positive proof it works** — *fully working, tested and working, boots, refurbished,
   excellent condition*. Negations are handled: "not fully working" doesn't count.

Each listing lands in one of three buckets, and the condition setting decides what
survives:

| Setting | Keeps |
|---|---|
| Strict | only listings that positively claim to work |
| Balanced *(default)* | working + unclear, rejects anything broken |
| Loose | everything not explicitly broken |

Rows show ✓ *says it works* or ? *condition unclear*, with the reason on hover.
Anything from eBay Refurbished skips the guesswork — it's graded and warrantied by
definition, so it is trusted rather than parsed.

---

## 5. UK only — how imports are kept out

Enforced in three places, with no override:

1. The eBay search carries `itemLocationCountry:GB` and `deliveryCountry:GB`.
2. Every result is re-checked against its own location afterwards; anything not `GB`
   is dropped and counted as `non-UK` in the log.
3. A title blocklist catches overseas sellers hiding behind UK-looking listings —
   *import, ships from China, US version, 110v, EU plug, no UK plug, customs*.

The market price gets the same treatment, so you're compared against UK prices.

---

## 6. Other sites

Two tiers, because sites genuinely differ:

**Searchable** — the site has a machine-readable endpoint, so its listings appear in
the table beside eBay's, judged and scored identically.

- **eBay UK — Buy It Now** — official API, fully supported, on by default. Rows are
  labelled *eBay Buy It Now* (plain *eBay* until 2.9). Before 2.9 the condition
  filter the app sent was one eBay does not accept (`conditions` only knows NEW and
  USED; the app also asked it for SELLER_REFURBISHED and the graded refurbished
  names), so searches came back full of brand-new accessories and almost nothing
  got through. It now sends eBay's numbered `conditionIds`, and a short list of
  "made for it" phrases (*case for*, *charger for*, *compatible with*…) is applied
  to every watch.

  2.9.1 fixed the bigger fault. Watches are written `thinkpad t480 OR thinkpad t490`.
  eBay's website reads OR; its API does not — it looked for listings containing
  every word, "or" included, and returned nothing for every watch with an OR in it
  (all but one). The app now sends alternatives in the API's own form,
  `(thinkpad t480, thinkpad t490)`. **Each alternative has to stand on its own**:
  `thinkpad t480 OR t490 OR t14` searches for anything called "t14", which is
  mostly car parts. The shipped watches were rewritten that way and an existing
  install's untouched watches are updated on first start; a query you have edited
  is left alone, so check yours. The 31 watches that shipped as Strict now ship as
  Balanced, and are moved once on upgrade: Strict was there to keep out the flood
  of parts listings the broken condition filter let in, and with that fixed it
  threw away every ordinary Used listing that did not say "tested" in its title.
  Set any watch back to Strict on the Watches tab.
- **eBay UK — auctions ending soon** — on by default, same API and keys. Shows only
  auctions closing within the next 12 hours, with the **current bid** rather than the
  start price, because an auction with three days left is priced at nothing and tells
  you nothing. This is where things genuinely go under value — a listing ending at 2am
  on a Tuesday with two bids. The price can still climb before it ends, so treat the
  discount as a starting point rather than a promise. Adjust the window with
  `auction_ending_within_hours` in config.json.
- **eBay UK — Refurbished** — on by default. eBay's own graded programme: Certified,
  Excellent, Very Good and Good. Only qualified sellers and brand outlets can list in
  these conditions, and every item carries a warranty (usually one to two years), so
  the condition guesswork is skipped entirely. Refurbished stock costs more than a
  private used sale, so the discount bar drops 15 points to account for the warranty —
  change that with `refurbished_discount_allowance` in config.json.

- **CeX — online stock** — on by default, back in 2.3. CeX's website searches its
  stock through Algolia, via a proxy on CeX's own domain, using a search-only key
  that every visitor's browser is handed. That key can read the index and nothing
  else, and it doesn't need a login, so the app uses it too — one small request per
  watch. Every box is tested, graded A/B/C and carries CeX's 24-month warranty, so
  it is treated like eBay Refurbished: the condition guesswork is skipped (the
  "not actually the item" words still apply, so chargers and cases for "macbook"
  are dropped), and the discount bar drops by the same 15 points. Only stock that
  can be bought online is shown; if a local store also has it, the row says so.

  Three things to know. It is the site's own search backend, not a published API:
  if CeX rotates the key, **Test** on the Settings tab says "refused", and the new
  values go in `config.json` as `cex_app_id`, `cex_api_key` and `cex_index` (they are
  in the `appsettings` call the site makes on load). CeX charges for delivery and
  the app does not know the rate — set `cex_delivery_charge` in `config.json` if you
  want totals to include it. And `cex_grades` and `cex_local_stores` are there to
  narrow grades or name your stores; the defaults are all three grades and no
  stores - add the towns of the CeX shops you can get to.

  The endpoint 2.2 tried is behind Cloudflare and refuses anything that isn't a
  browser. The search proxy is what the site itself talks to for results, and it
  answered a plain request without a referrer, which is why it is worth another go.

- **Back Market** — **off by default since 2.8, because it has stopped working.** Its
  site searches an Algolia index through a proxy on its own domain. That proxy
  answered a plain request with no key when this was added in 2.5; it now replies
  `bot-need-challenge` (HTTP 403) to anything that isn't a browser that has passed
  its check. The code is still there and Test will say if it starts answering again.
- **musicMagpie** — **off by default since 2.8, for the same reason.** Its store's
  search service (`search.musicmagpie.co.uk`) now sits behind a Cloudflare "Just a
  moment" page.

  Getting past either check means pretending to be a browser, which is the thing
  this app doesn't do. If you upgraded from an older version your two switches are
  still on; the scan skips a source that refuses, so nothing breaks, but you may as
  well turn them off under Settings (both lists: sources and market price).
- **Cash Converters** — on by default (2.5). Its own listing API, newest first.
  Postage is added to the total; collection-only stock is dropped unless the store is
  in `local_towns` (config.json — empty by default, so add the towns you can get
  to), because a bargain in Torquay is not a bargain. Condition is the shop's
  2–5 rating where it gives one.
- **Reboxed, Hoxton Macs, UR, Stock Must Go** — on by default (2.7). Four refurbishers
  that run on Shopify: phones, tablets and consoles (Reboxed, UR), Macs and iPads
  (Hoxton Macs) and ex-business Dell, HP and Lenovo laptops (Stock Must Go). Every
  Shopify shop publishes its catalogue as plain JSON at `/products.json`, so rather
  than searching each shop once per watch the app reads the whole catalogue (250
  products a page, up to `shopify_max_pages`, 8 by default), keeps it for
  `shop_cache_hours`, and matches every watch against it by name. Colours and grades
  of the same model collapse to the cheapest one in stock; different capacities stay
  as separate rows. Each has its own switch and Test button, and each is also a
  market price source.
- **The iOutlet** — on by default (2.8). Refurbished phones, iPads, Macs and Apple
  Watches, graded, 12-month warranty. It runs on WooCommerce, whose Store API
  (`/wp-json/wc/store/v1/products`) is public by design, so the catalogue is read
  the same way as the Shopify shops: about 750 products, 100 a page. It lists every
  colour and grade as its own product; the app folds those into one row per model
  and shows the cheapest.
- **Cash Generator** — on by default (2.8). The other high-street pawn chain, and
  the biggest single addition: about 12,000 one-off items across its branches, on
  Shopify. Each item carries the branch's grade (A to D; the faulty-and-spares grade
  F is left out) and whether the branch will post it. Collection-only stock is
  dropped unless the branch is in `local_towns`, as with Cash Converters. Postage is
  worked out at checkout and is **not** in the total shown. The first scan after
  starting reads all 48 pages, which takes under a minute; after that it is kept for
  `shop_cache_hours`.
- **Harrison Cameras — used** — on by default (2.8). A camera shop on Shopify; only
  its used stock is read (about 1,300 cameras, lenses and accessories), so it only
  ever matches the camera watches. MPB and Wex, the obvious ones, both refuse
  anything that isn't a browser.
- **Your stores** — any other Shopify or WooCommerce shop. Add it to `config.json`:

  ```json
  "shopify_stores": [
    {"name": "Shop name", "domain": "www.example.co.uk"}
  ]
  ```

  and it is searched the same way under the **Your stores** switch; Test says
  whether the address answers. (The setting is still called `shopify_stores` so
  older config files keep working; the app tries Shopify first, then WooCommerce.)
  To check a shop yourself, open `https://its-address/products.json` in a browser
  for Shopify, or `https://its-address/wp-json/wc/store/v1/products` for
  WooCommerce — a page of JSON means yes. Plenty of WooCommerce shops lock that
  address, and those can't be added. Only
  add shops you would actually buy from: their stock is treated as tested, so the
  condition wording is not second-guessed.

  Shop results are cached in memory for `shop_cache_hours` (6) so an automatic scan
  every 40 minutes doesn't hit every shop with a few hundred requests each time.
  None of these is a published API; each has a Test button, and one that starts
  refusing is skipped for the rest of the scan while the others carry on.

**Feeds** — no search, so each is fetched once per scan and every item matched
against every enabled watch (the watch's query, whole-word, any OR-alternative; then
the watch's own excludes and spec filters). They appear on the **Feeds** tab.

- **HotUKDeals** — on by default. The site's `rss/new` and `rss/hot` feeds, and from
  2.8 its **Amazon Resale** tag feed (`rss/tag/amazon-warehouse`): returned and
  open-box Amazon stock that somebody has spotted and posted, about thirty items
  covering the last two or three weeks. Add other tag feeds
  (`hukd_tags: ["laptop"]` in config.json) for more depth. Price and merchant come
  from each item's summary; deals with no price in it are skipped.
- **r/hardwareswapuk** — off by default, and at the last check (December 2026)
  Reddit refused it with a 403. Press Test; if Reddit is refusing, leave it off.

### Amazon

Asked for most, and the answer is no. What was checked in December 2026:

- **The official API.** Amazon's Product Advertising API was retired in spring 2026
  in favour of the Creators API. Both are for Amazon Associates only, and the
  Creators API needs ten qualifying sales through your affiliate links in the last
  thirty days, every thirty days, or access is paused. A personal deal finder never
  has those sales. This is the only route Amazon allows, and it is closed.
- **Reading the search pages.** They do load from a home connection without a
  login. It still isn't going in: Amazon's conditions of use forbid robots and data
  gathering in so many words, a page of results is about 1.4 MB of markup that
  changes without notice, and a scan of every watch is the sort of traffic that gets
  an address shown CAPTCHAs.
- **Price trackers.** Keepa has a proper API and charges about €49 a month for it.
  CamelCamelCamel's feeds are behind a Cloudflare check.

So there are two things the app does instead, both of which work: the **Amazon
Resale** quick link opens your search in Amazon's returned-and-open-box section, and
the HotUKDeals feed above carries the Amazon deals other people have found.

**Quick links** — Back Market, CeX, Vinted, musicMagpie, Amazon Resale, Cash
Converters, eBay Buy It Now, eBay auctions ending, Gumtree and Facebook Marketplace.
The app builds the equivalent search URL,
with your price cap applied where the site supports it, and opens it in your
browser. Scraping them would break within weeks, get the machine blocked, and
breaches their terms; a link that opens the right search does neither and never
breaks.

Two of those were looked at properly for 2.3 and don't qualify: **Vinted**'s
catalogue API sits behind DataDome, which returns a 403 block page to anything
that isn't its own site's JavaScript — even a fetch from a real browser tab on
vinted.co.uk was refused — so a Python client would be blocked within days, and
**Facebook Marketplace** shows nothing without a signed-in account. Both are the
"link that always works" case.

**Gumtree** serves its search as a web page and nothing else: no feed, no data
behind it that a program can ask for. Picking listings out of page markup is the
scraping described above, and its sellers are private with no buyer protection, so
it stays a link. **Freegle** has an open API for free items near a postcode — a
different kind of thing, not built yet.

Also tried for 2.8 and turned away as not-a-browser, so not added: MPB, Wex, Currys,
Argos, Very, Scan, OnBuy, Shpock, Depop, Richer Sounds and CCL. A handful of small
refurbishers did answer (Tier1 Online, Student Computers, Loop Mobile, Handtec,
Clove) but had almost nothing that matched a watch; any of them can go under
**Your stores** if you buy from them.

If another site turns out to have something usable, adding it means one function in
`dealhunter/sources.py` that returns records in the standard shape and one line in
its `SOURCES` table. Everything else — the UK check, condition gates, spec filters,
scoring, storage, the UI — already handles it.

---

## 7. Running from the terminal

Useful for a scheduled scan without opening the window:

```bash
python3 app.py --scan                     # scan everything switched on
python3 app.py --scan --watch "ThinkPad"  # just one
python3 app.py --scan --group Storage     # one category
python3 app.py --list                     # show all watches
python3 app.py --browser                  # skip the native window
```

macOS, scan every 30 minutes in the background:

```bash
crontab -e
*/30 * * * * cd ~/GitHub/deal-hunter/app && /usr/bin/python3 app.py --scan
```

Windows: Task Scheduler → Create Basic Task → Daily, repeat every 30 minutes →
Start a program → `pythonw.exe`, arguments `app.py --scan`, start in the app folder.

---

## Where things live

| | macOS | Windows |
|---|---|---|
| Config, database, keys, log | `~/Library/Application Support/Deal Hunter` | `%APPDATA%\Deal Hunter` |

**Coming from eBay Deal Hunter (2.7 or older)?** The folder used to be called
`eBay Deal Hunter`. The first time 2.8 starts it renames that folder to
`Deal Hunter`, in one step, with your config, database, keys and log inside. Nothing
is copied, merged or deleted. Close the old version first. If the rename can't be
done (on Windows, when the old version is still open) the app carries on using the
old folder, says so in the log, and tries again next time. If both folders somehow
hold data, the new one is used and the old one is left alone for you to sort out.

Deleting that folder resets everything. The keys file is written owner-readable only.
The app's window talks to a server bound to `127.0.0.1` and every request carries a
token generated fresh at startup, so nothing else on the machine — or the network — can
reach it.

---

## Troubleshooting

**"Could not get an eBay token (HTTP 401)"** — Sandbox keys. Use the Production keyset.

**Nothing from eBay for one watch** — if you wrote its query yourself, make each
side of every OR a complete search (`dyson v8 OR dyson v11`, not `dyson v8 OR v11`).
The Activity log line `[eBay Buy It Now] 0 kept | 0 rejected…` with every figure at
zero means eBay returned nothing at all for the query.

**Nothing found** — caps too tight or the discount threshold too high. Loosen
`Max £` first, then drop `Under mkt %` to 25. Then read the activity log:

```
[eBay refurb] 12 kept | 47 rejected on condition | 2 off-spec | 9 non-UK | 3 new
```

A big *rejected on condition* number means the query is pulling in parts listings —
tighten it, or relax that watch from Strict to Balanced. A big *non-UK* number means
the filter is doing its job.

**A row says *whole watch* where a model price was expected** — either the title
names no model, eBay had fewer than five clean listings of it, or the scan had used
its 40 lookups; the next scans pick up the rest. The Activity log ends each scan
with how many models were looked up.

**"only N clean comparables (need 5) — not scoring against the market this time"** —
across every market source there were too few fair comparisons. That watch's baseline
query is too narrow or too odd; it should read like a title a normal seller would
write. Finds are still listed, just without a discount figure.

**Window doesn't open, app quits immediately** — run `python3 app.py --browser` from a
terminal in the app folder and read the error. It falls back to your browser rather
than failing outright, so this should be rare. In the browser there is no window to
close, so a **Quit** button appears in the toolbar — use that to stop it.

**Window shows "Starting…" and nothing else** — it will now say why in the status
line. Usually a typo in a hand-edited `config.json`; the message names the file.

**"Network problem reaching eBay"** — the scan stops at the first watch rather than
timing out on every one; it retries each call once first. Auto will try again on the
next interval.

**Rate limited / "Paused to stay inside eBay's daily allowance"** — eBay allows 5,000
searches a day. Each watch costs about three per scan (the market price is kept for
12 hours), so 39 watches on is roughly 120 a scan, plus up to 40 model lookups. The app counts every eBay call it
makes over a rolling 24 hours (the count survives closing the app) and Auto is built
so it cannot reach the limit:

- The interval you set is a minimum. If it would spend more than the daily budget —
  4,500 calls, leaving 500 spare for scans you start yourself — Auto quietly runs less
  often: with everything on that is about every 40 minutes, however low the setting.
  Settings shows the interval actually in use. Turn watches off to scan more often.
- An automatic scan only starts if the budget can pay for a whole one; otherwise it
  waits, and the status line says *waiting for eBay's daily allowance*.
- If a scan reaches the budget part-way it stops there and says when it can carry on.
  **Scan now** may use the spare 500, and stops 50 short of eBay's limit.

The budget is `ebay_daily_call_budget` in `config.json` (100 to 4,900). If eBay itself
ever answers 429 the scan stops at once. CeX and the other shops don't count towards any
of this.

**"CeX search refused the request (HTTP 403)"** — either CeX has rotated its search
key (see section 6 for where the new one lives) or its proxy has started refusing
non-browser requests. The scan carries on with eBay; CeX is just skipped until it
works again.

---

## What's in the box

```
app.py                  entry point - window, CLI, self-test, crash net
dealhunter/
  core.py               the engine: search, condition judging, scoring, storage
  sources.py            Cash Converters, the Shopify and WooCommerce shops, HotUKDeals, Reddit
  pricing.py            the model's own market price, and price history
  sites.py              the curated quick-link list for other sites (CeX search itself is in core.py)
  server.py             local HTTP server and JSON API
  ui.py                 the interface, one self-contained page
  theme.py              the Phosphor glass, Phosphor purple, Dark and Light palettes (shared with my other apps)
  paths.py              per-platform data folder
tools/
  make_icons.py         draws the app icon
  make_preview.py       exports a read-only HTML snapshot of the dashboard
  ensure_python.ps1     finds or installs a Python on Windows
dealhunter.spec         PyInstaller build definition (both platforms)
build-app.command       double-click Mac build -> app/dist/Deal Hunter.app
build-exe.bat           double-click Windows build -> app\dist\Deal Hunter.exe
run.command             run from source on the Mac (makes its own .venv)
run.bat                 run from source on Windows (makes its own .venv)
```

---

*Built for my own use, in collaboration with AI (Anthropic's Claude). I described the problems, made the decisions and tested the results; Claude wrote much of the code. Shared as-is — a personal fix, not a product. No support and no warranty.*

## Licence

MIT No Attribution (MIT-0): do whatever you like with it - no credit needed, no warranty. See `LICENSE`.
