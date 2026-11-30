# Critic over the reviewed product plan, 2026-11-30

`ace plan-new --critic-report` ran the planner's critic (`ace/planner.py: critique`) over every
entry of `data/products/plan.json`. The plan was **not** changed: this list is for a human to
review. Many flags are expected to be acceptable on reading (a role that says "most", a
calculator page that also discusses a product), so treat each as a question, not a verdict.

- Entries in the reviewed plan: 2393 (1148 with a box)
- Entries flagged: 64

| Reason | Entries |
|---|---|
| low-intent page | 35 |
| medical wording in page URL | 14 |
| medical wording in topic | 6 |
| price claim in role | 5 |
| medical wording in keywords | 4 |
| medical wording in role | 4 |
| required word is under 3 letters | 4 |
| price claim in topic | 3 |
| superlative in role | 2 |

## Flagged entries

| Page | Topic | Reasons |
|---|---|---|
| efficientgptprompts.com/anxiety-and-stress-relief-journal-prompts | stress relief journaling | medical wording in page URL: 'anxiety'; medical wording in keywords: 'anxiety' |
| frenchyfab.com/french-bulldog-ear-infection-blueprint | french bulldog ear care | medical wording in page URL: 'infection' |
| frenchyfab.com/french-bulldog-healthy-treats-guide | healthy french bulldog treats | price claim in role: 'budget' |
| frenchyfab.com/french-bulldog-separation-anxiety | french bulldog separation anxiety | medical wording in page URL: 'anxiety'; medical wording in topic: 'anxiety' |
| frenchyfab.com/french-bulldog-skin-fold-yeast-infection | french bulldog skin fold care | medical wording in page URL: 'infection' |
| frenchyfab.com/french-bulldog-tail-pocket-infections-guide | french bulldog tail pocket | medical wording in page URL: 'infections' |
| frenchyfab.com/french-bulldog-weight-management-framework | french bulldog weight loss | price claim in role: 'budget' |
| frenchyfab.com/noise-fear-in-french-bulldogs | french bulldog noise fear | medical wording in keywords: 'anxiety' |
| frenchyfab.com/recognizing-and-managing-arthritis-in-french-bulldogs | french bulldog arthritis | medical wording in page URL: 'arthritis'; medical wording in topic: 'arthritis' |
| gearuptofit.com/fitness-and-health-calculators/advanced-fitness-calculator | fitness metrics | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/basal-metabolic-rate-calculation-tool | basal metabolic rate | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/body-fat-calculator | body fat measurement | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/body-mass-index-calculation-tool | bmi | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/daily-calorie-intake-calculation-tool | daily calorie intake | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/daily-calories-burned-calculation-tool | daily calories burned | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/fat-burning-heart-rate-calculator | fat burning heart rate zones | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/fat-loss-protein-calculator | protein for fat loss | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/ideal-body-weight-ibw-calculator | ideal body weight | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/lean-body-mass-calculator | lean body mass | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/macro-calculator | macro tracking | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/meal-calorie-calculator | meal calorie counting | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/sleep-efficiency-calculator | better sleep | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/the-best-tdee-calculator | tdee and energy balance | low-intent page: calculator page |
| gearuptofit.com/fitness-and-health-calculators/the-effectiveness-of-digital-blood-pressure-monitors | home blood pressure monitors | medical wording in page URL: 'blood pressure'; medical wording in topic: 'blood pressure'; medical wording in keywords: 'blood pressure'; medical wording in role: 'blood pressure' |
| gearuptofit.com/fitness/setting-up-a-home-gym-on-a-budget | budget home gym | price claim in topic: 'budget' |
| gearuptofit.com/health/supplements/ranking-the-best-over-the-counter-weight-loss-pills | otc weight loss aids | medical wording in page URL: 'weight loss pills' |
| gearuptofit.com/nutrition/top-10-fat-burners-of-2025 | fat burner supplements | medical wording in page URL: 'fat burners'; medical wording in topic: 'fat burner'; medical wording in keywords: 'fat burner' |
| gearuptofit.com/review/amazfit-band-7 | amazfit band 7 | price claim in role: 'budget' |
| gearuptofit.com/review/best-budget-gps-running-watch-under-200 | budget gps running watches | price claim in topic: 'budget'; price claim in role: 'budget' |
| gearuptofit.com/review/best-budget-smartwatches-for-fitness-tracking | budget fitness smartwatches | price claim in topic: 'budget'; price claim in role: 'affordable' |
| gearuptofit.com/running/heart-rate-zone-calculator | heart rate zone training | low-intent page: calculator page |
| gearuptofit.com/running/how-to-choose-the-right-running-shoes | choosing running shoes | superlative in role: 'most' |
| gearuptofit.com/running/running-calorie-calculator | tracking running calories | low-intent page: calculator page |
| gearuptofit.com/running/running-pace-calculator | running pace | low-intent page: calculator page |
| gearuptofit.com/running/vo2-max-calculator | vo2 max tracking | low-intent page: calculator page |
| gearuptofit.com/running/zone-2-running-calculator | zone 2 running | low-intent page: calculator page |
| gearuptogrow.com/productivity/time-blocking-for-adhd-adults | time blocking for adhd | medical wording in page URL: 'adhd'; medical wording in topic: 'adhd' |
| micegoneguide.com/diseases-from-mice | mouse-borne disease prevention | medical wording in page URL: 'diseases'; medical wording in topic: 'disease' |
| micegoneguide.com/signs-of-mice-infestation | signs of mice | required word 'uv' is under 3 letters |
| mysticaldigits.com/astrology-and-crystal-healing | astrology and crystals | medical wording in page URL: 'healing' |
| mysticaldigits.com/best-numerology-calculator | numerology calculations | low-intent page: calculator page |
| mysticaldigits.com/calculate-your-karmic-number-with-our-calculator | karmic numbers | low-intent page: calculator page |
| mysticaldigits.com/calculate-your-psychic-number-with-our-calculator | psychic number | low-intent page: calculator page |
| mysticaldigits.com/calculate-your-soul-number-with-our-free-calculator | soul number | low-intent page: calculator page |
| mysticaldigits.com/chaldean-numerology-calculator | chaldean numerology | low-intent page: calculator page |
| mysticaldigits.com/discover-your-life-path-with-mobile-numerology-calculator | life path numbers | low-intent page: calculator page |
| mysticaldigits.com/find-your-lucky-name-with-the-ultimate-calculator | name numerology | low-intent page: calculator page |
| mysticaldigits.com/free-personal-numerology-reading-calculator | numerology readings | low-intent page: calculator page |
| mysticaldigits.com/house-numerology-calculator-guide | house numerology | low-intent page: calculator page |
| mysticaldigits.com/karmic-debt-number-calculator-13-14-16-19 | karmic debt numbers | low-intent page: calculator page |
| mysticaldigits.com/life-path-number-calculator | life path numbers | low-intent page: calculator page |
| mysticaldigits.com/numerology-business-name-calculator-boost-your-success | business name numerology | low-intent page: calculator page |
| mysticaldigits.com/numerology-love-meter-calculator | numerology love compatibility | low-intent page: calculator page |
| mysticaldigits.com/numerology-name-numbers-reading-calculator | name number numerology | low-intent page: calculator page |
| mysticaldigits.com/numerology-spiritual-healing | numerology and spiritual balance | medical wording in page URL: 'healing' |
| mysticaldigits.com/pythagorean-numerology-calculator-guide | pythagorean numerology | low-intent page: calculator page |
| mysticaldigits.com/street-address-residence-number-compatibility-calculator | house number compatibility | low-intent page: calculator page |
| mysticaldigits.com/the-numerology-of-tarot-cards-how-can-tarot-cards-reveal-our-future | tarot and numerology | superlative in role: 'most' |
| plantastichaven.com/african-house-plants | african house plants | required word 'zz' is under 3 letters |
| plantastichaven.com/best-indoor-plants | indoor plants | required word 'zz' is under 3 letters |
| plantastichaven.com/houseplant-pest-control | houseplant pests | medical wording in role: 'treats' |
| plantastichaven.com/houseplants-for-low-light | low-light houseplants | required word 'zz' is under 3 letters |
| plantastichaven.com/philodendron-plants-pests-and-diseases | philodendron pests | medical wording in page URL: 'diseases'; medical wording in role: 'treats' |
| plantastichaven.com/troubleshooting-philodendron-plants | philodendron problems | medical wording in role: 'treats' |
