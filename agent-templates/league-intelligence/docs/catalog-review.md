# Offline storefront review

Run these commands from a workspace with the four sibling repositories, an installed
Machina CLI with the stage command, and a built SportsClaw checkout. Use a fresh
temporary directory so that the preview never enters public assets.

```sh
out=$(mktemp -d)
python3 machina-templates/scripts/build_sports_catalog.py "$out/draft.json"
node machina-www/scripts/preview-sports-map.mjs "$out/draft.json" > "$out/map.json"
node sportsclaw/scripts/check-draft-commerce.mjs "$out/draft.json" "$out/map.json"
verify-commerce stage --draft "$out/draft.json"
```

The builder preserves the existing 12 paths. The proposed free fixture resolver returns
identity only. Schedule, standings, injuries and event context target EPL, UCL, NFL
and NBA at a proposed $0.01 per result. Market history, movement for one outcome
and observed player trends are proposed at $0.02 each. No listed price implies a
source license or live availability. The original captured examples are for development.

Stage exits 2 while evidence is missing. Supply a JSON document via --evidence with
catalog_sha256 from the report and paths keyed by the exact route. Each route maps
the reported missing keys to references to actual evidence. Reviewers must inspect
these references independently. A complete submission only makes the draft ready
for review. None of these commands register a service, modify prices or spend money.
