Requires: auth
Personal finance tracker. The dashboard at `/` plots income, expenses, profit, savings rate, and expense categories for a chosen period. The add page at `/add` takes quick income and expense entries with category hints from the user's own past categories.
Each entry is converted to the user's default currency (EUR until changed) at the rate for its date, cached per day. Rates come from the ECB (Frankfurter API), except RUB, which comes from the Bank of Russia daily feed. A currency CBR lacks is bridged through EUR. The converted amount is stored with the entry, so old totals do not move when rates change.
Changing the default currency converts every existing entry. Charts use Chart.js 4.5.1, vendored at `app/static/vendor/chart.umd.min.js`, which a module removal must also delete.
Follow-ups not built: editing entries, budgets, CSV import, accounts, custom categories, other currencies outside the ECB and CBR feeds.
