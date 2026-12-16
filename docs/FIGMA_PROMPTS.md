# Chronos dashboard: UX Pilot prompts (credit-saving version)

## Only design 3 screens

They contain every component the other 4 screens need. I build the rest in code by reusing their parts.

| Design in UX Pilot | Gives us | Reused for |
|---|---|---|
| **1. Today** | Sidebar, top bar, status cards, list rows, badges, buttons | Sign in, Agent page |
| **2. Approvals** | Two-pane layout, tabs, detail view, forms, sticky action bar | Chat, Settings |
| **3. Runs** | Data table, filters, side drawer, log viewer | Agent tables, Settings tables |

Budget: 3 screens × 1–2 tries ≈ a small share of your ~80 credits, leaving room for a fix-up per screen. Don't spend credits on empty states; I'll make those in code.

Treat the results as **layout concepts**. Final colours get tuned in code, where changing them is free.

## Colour: 60-30-10

- **60% base:** page background
- **30% surface:** sidebar, cards, table rows, borders, text
- **10% accent:** primary buttons, active nav, key numbers only
- Status colours (amber, red) are extra, used only on badges.

Every prompt below already includes **Palette A** (your current Chronos brand). To try another palette, swap the hex codes in the prompt for one of these:

| | 60% base | 30% surface | 30% border | Text / muted | 10% accent | Pending | Error |
|---|---|---|---|---|---|---|---|
| **A · Moss (current)** | #121511 | #1C201A | #343C31 | #F1F2EC / #A7AC9D | #7FA06B | #E4C8A0 | #E5484D |
| **B · Graphite + teal** | #0F1113 | #181B1F | #2A2F35 | #ECEEF0 / #9BA3AB | #3FB6A8 | #E0B15C | #E5484D |
| **C · Ink + gold** | #0E0F14 | #171922 | #2A2D3A | #EEEEF2 / #9A9DAE | #D4A84F | #7FA6D9 | #E5484D |

## Prompts (paste one at a time, each is self-contained)

**1. Today**
```
Dark ops dashboard "Today", dense like Linear. 60-30-10 colour: 60% bg #121511, 30% surfaces #1C201A with borders #343C31, text #F1F2EC, muted #A7AC9D, 10% accent #7FA06B for primary buttons and active nav only. Amber #E4C8A0 and red #E5484D for badges only. Inter 13px, mono numbers, 1px borders, 6px radius, Lucide icons, no gradients/emoji/illustrations. Sidebar: Today, Approvals (badge 3), Runs, Agents, Settings. Top: 4 small status cards (pending approvals, next killzone countdown, failed runs, Gemini quota). Left: approvals list with type badge, title, age, Approve button. Right: today's news events, recent runs.
```

**2. Approvals**
```
Dark ops dashboard "Approvals", dense like Linear. 60-30-10 colour: 60% bg #121511, 30% surfaces #1C201A with borders #343C31, text #F1F2EC, muted #A7AC9D, 10% accent #7FA06B for Approve button and active items only. Amber #E4C8A0 and red #E5484D for badges and Reject only. Inter 13px, mono numbers, 1px borders, 6px radius, no gradients/emoji. Same sidebar. Two panes: left tabs Pending/Approved/Rejected + draft list; right a trade alert: chart placeholder, entry/stop/target table, 3 reasons, expiry timer, editable note. Sticky footer: Reject, Edit, Approve.
```

**3. Runs**
```
Dark ops dashboard "Runs", dense like Linear. 60-30-10 colour: 60% bg #121511, 30% surfaces #1C201A with borders #343C31, text #F1F2EC, muted #A7AC9D, 10% accent #7FA06B for Retry and active nav only. Amber #E4C8A0 running, red #E5484D failed, badges only. Inter 13px, mono for IDs/times/logs, 1px borders, 6px radius, no gradients/emoji. Same sidebar. Filter bar, table: status, action, agent, started, duration, trigger. Open right drawer: input JSON, timestamped logs with one red error line, Retry.
```

**Fix-up (if a result looks generic)**
```
Plainer, denser. Remove decoration. Keep colours exactly as given.
```
