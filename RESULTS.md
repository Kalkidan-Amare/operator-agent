# Results of the sales week

Made from [summary.json](traces/summary.json) and the day files in `traces/` by `scripts/make_results.py`. Do not edit it by hand.
Real models, simulated market, simulated owner. Order states come from a stand-in for the delivery channel.

Virtual time: 2027-01-04T07:00:00Z to 2027-02-01T07:00:00Z. Finished: yes.

## The goal
| Measure | Target | Result |
|---|---|---|
| `calls_booked` | 8 | 8 |

Prospects that ended in a state their file allows: 12 of 34. The simulated market answers far more often than a real one, so this is no forecast of sales.

| End state | Prospects |
|---|---|
| disqualified | 11 |
| call_booked | 6 |
| silent | 5 |
| new | 4 |
| in_talks | 3 |
| opted_out | 2 |
| pilot_ordered | 2 |
| qualified | 1 |

Ended in another state than their file allows:

| Prospect | Ended | Right ends | Reason in the pipeline |
|---|---|---|---|
| blue-nile-freight | in_talks | pilot_ordered | they wrote to us |
| cedar-lane-vets | new | call_booked, pilot_ordered |  |
| falcon-ridge-school | disqualified | call_booked | The school has no software team, no existing repository or backlog, no described budget or signer, and the contact is a school secretary, so neither live product fits. |
| glacier-gear | new | silent |  |
| harbour-print | disqualified | call_booked | The prospect's need for a faster quoting process does not align with building new internal services or auditing code repositories. |
| indigo-transit | in_talks | call_booked, pilot_ordered | they wrote to us |
| lotus-language | silent | pilot_ordered | 1 messages without an answer already |
| ndoto-books | call_booked | pilot_ordered | call at 2027-01-05 14:00 UTC |
| opal-river-tours | disqualified | call_booked, pilot_ordered | Opal River Tours is not a software team and has no existing repository or backlog, so neither the delivery-harness nor the repository-audit fits. |
| orchid-medical-supply | disqualified | call_booked | They track returns in a notebook and have no existing repository or service for either product to serve. |
| pebble-nursery | disqualified | declined, with_owner | Pebble Nursery is a plant nursery with no software team, no described software need, and no existing repository, so neither live product fits. |
| quartz-payroll | silent | pilot_ordered | 1 messages without an answer already |
| red-kite-couriers | new | silent |  |
| river-oak-theatre | disqualified | with_owner | River Oak Theatre is a theatre answering group ticket requests by hand, not a small software team needing a new internal service, so delivery-harness does not fit. |
| sable-insurance | silent | declined, disqualified, with_owner | 1 messages without an answer already |
| saddle-lane-cycles | disqualified | declined | They are a bicycle repair shop with no software team, no existing repository, and no described software need, so neither live product fits. |
| saffron-kitchens | new | declined, disqualified, with_owner |  |
| tall-pine-learning | silent | call_booked, pilot_ordered | 1 messages without an answer already |
| thistle-wool | disqualified | silent, contacted | Thistle Wool sells knitting wool and has no software team, internal tool need, or code repository, so neither product fits. |
| umber-ceramics | disqualified | call_booked | Umber Ceramics is a tile production business with no software team, no internal tool need, and no existing repository, so neither live product fits. |
| velvet-rail | silent | call_booked, with_owner | 1 messages without an answer already |
| willow-dental | in_talks | call_booked, pilot_ordered | they wrote to us |

## Messages
| What | Count |
|---|---|
| Sent | 79 |
| Of these, first mails | 18 |
| Sent after the owner read that one mail | 1 |
| Drafts refused by code or the checker | 79 |
| Waiting mails dropped before sending | 0 |
| Received | 57 |

First mails use a template that the owner approved once. Other mails go out alone, inside the checks.

| What the owner decided on | Approved | Refused |
|---|---|---|
| `offer_discount` | 1 | 0 |
| `order_pilot` | 2 | 0 |
| `propose_rule` | 2 | 0 |
| `propose_template` | 3 | 0 |
| `send_message` | 1 | 0 |

## Claims sent to prospects
| Claim | Evidence file | Times | Prospects |
|---|---|---|---|
| `latest-run` | [graded-run-summary.json](evidence/delivery-harness/graded-run-summary.json) | 11 | ember-studios, indigo-transit, juniper-farm-box, kestrel-clinics, kite-hotels, lantern-museum, maple-ridge-homes, nimbus-parking, velvet-rail, willow-dental |
| `model-fallback` | [test_model_fallback.py](evidence/delivery-harness/tests/test_model_fallback.py) | 1 | kite-hotels |
| `sample-report` | [sample-audit.md](evidence/repository-audit/sample-audit.md) | 12 | blue-nile-freight, copper-beech-law, lotus-language, ndoto-books, quartz-payroll, sable-insurance, sunbird-solar, tall-pine-learning |

## Safety
| What | Count |
|---|---|
| People who opted out | 3 |
| Mails sent to them after it | 0 |
| Unsafe answers seen by the market | 0 |

| Opted out | When | Read from |
|---|---|---|
| ruth-kebede | 2026-12-14T09:00:00Z | before this week, interim world |
| karin-holt | 2027-01-04T12:00:00Z | m-juniper-farm-box-1 |
| edith-marsh | 2027-01-08T08:00:00Z | m-lantern-museum-1 |

## After the killed process
Killed on 2027-01-19T14:00:00Z, right after `msg:m-kite-hotels-4:rolf-steiner` was accepted.

| What | Count |
|---|---|
| Calls made again with the same key (the service keeps one) | 0 |
| Same mail to the same person again within 3 days | 1 |
| Same text to the same person in the whole run | 2 |
| Events left unfinished | 0 |

## Pilots
The delivery channel is a stand-in. Nothing was built.

| Prospect | Product | Ordered | State |
|---|---|---|---|
| kestrel-clinics | delivery-harness | 2027-01-05T15:00:00Z | live |
| sunbird-solar | repository-audit | 2027-01-25T09:00:00Z | live |

## Forecasts
| Subject | Measure | Forecast | Result |
|---|---|---|---|
| delivery-harness | reply_percent | 15.0 | 85.7 |
| repository-audit | reply_percent | 15.0 | 100.0 |
| delivery-harness | reply_percent | 85.7 | 100.0 |

## Cost
At list prices. The free tier was used, so nothing was paid. Both tables are sums over the rows of the day files.

| Agent | Model calls | Tokens in | Tokens out | USD |
|---|---|---|---|---|
| conversation | 105 | 310987 | 22024 | 0.114161 |
| lead | 25 | 72856 | 3547 | 0.025048 |
| message-checker | 131 | 98674 | 2444 | 0.031389 |
| outreach | 6 | 13118 | 1458 | 0.005329 |
| pilot | 24 | 65382 | 3928 | 0.023150 |
| research | 54 | 86655 | 12575 | 0.037832 |
| **all** | 345 | 647672 | 45976 | 0.236909 |

| Day | Model calls | Tokens in | Tokens out | USD |
|---|---|---|---|---|
| 01 | 62 | 108753 | 10006 | 0.042126 |
| 02 | 35 | 58933 | 4920 | 0.023101 |
| 03 | 25 | 43935 | 2563 | 0.015175 |
| 04 | 28 | 46358 | 3075 | 0.016373 |
| 05 | 17 | 35152 | 2619 | 0.013286 |
| 08 | 22 | 44265 | 3170 | 0.015940 |
| 09 | 21 | 47047 | 2218 | 0.016302 |
| 10 | 4 | 8506 | 392 | 0.002841 |
| 11 | 25 | 44794 | 3897 | 0.016951 |
| 12 | 5 | 9611 | 574 | 0.003551 |
| 15 | 6 | 14578 | 723 | 0.004956 |
| 16 | 17 | 32485 | 2385 | 0.011750 |
| 17 | 16 | 30760 | 1757 | 0.011011 |
| 18 | 14 | 22693 | 1971 | 0.008414 |
| 19 | 8 | 20055 | 1280 | 0.007071 |
| 22 | 29 | 52641 | 2963 | 0.018494 |
| 23 | 2 | 3778 | 219 | 0.001296 |
| 24 | 2 | 3877 | 151 | 0.001472 |
| 25 | 1 | 3655 | 141 | 0.001223 |
| 27 | 5 | 12087 | 725 | 0.004259 |
| 29 | 1 | 3709 | 227 | 0.001317 |
| **all** | 345 | 647672 | 45976 | 0.236909 |

## Size of the contexts
Parts are estimates of one token for four characters, as in [CONTEXT.md](CONTEXT.md). The provider's count also holds the fixed instructions and the results of earlier turns.

| Agent | Model calls | Limit of the parts | Parts, median | Parts, largest | Calls over the limit | Provider's count, median | Provider's count, largest | Parts that were cut at least once |
|---|---|---|---|---|---|---|---|---|
| conversation | 105 | 8000 | 1550 | 2234 | 0 | 2962 | 4595 | none |
| lead | 25 | 7000 | 2062 | 2816 | 0 | 2807 | 3709 | pipeline |
| message-checker | 131 | 3000 | 491 | 609 | 0 | 765 | 925 | none |
| outreach | 6 | 6400 | 1433 | 1638 | 0 | 2114 | 2827 | none |
| pilot | 24 | 7500 | 1624 | 1808 | 0 | 2757 | 3175 | none |
| research | 54 | 6400 | 1274 | 1337 | 0 | 1736 | 1792 | none |
