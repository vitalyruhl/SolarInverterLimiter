# Home Assistant integration

This folder mirrors the live Home Assistant setup that feeds and visualizes
SolarInverterLimiter (SIL) and SolarBatteryTelemetry (SBT). The files are
exported from the live system; keep them in sync when the live configuration
changes. No credentials, tokens or mobile device IDs are stored here; replace
the `<...>` placeholders with local values.

## File map

| Repository file | Live location | Content |
| --- | --- | --- |
| `sil-mqtt.yaml` | `/config/mqttsensors.yaml` | SIL MQTT sensors and negative-price binary sensor |
| `sbt-mqtt.yaml` | `/config/mqttsensors.yaml` | SBT BMS/Victron sensors, binary sensors, MOS permission switches and buttons |
| `mqtt-discovery.json` | retained `homeassistant/.../config` topics | Discovery payloads: SIL operating-mode select, ChargePlan, DischargeBudget, configured maximum output, uptime; SBT cell voltages and diagnostics |
| `energy-templates.yaml` | `/config/templates.yaml` | Meter, power, self-consumption, money-saved, current price and SBT yield templates; SBT BMS control switch |
| `energy-meters.yaml` | `/config/sensors.yaml`, `/config/meterconfig.yaml`, `/config/configuration.yaml` | `money_saved_total` integral, utility meters, SBT BMS control REST commands |
| `energy-automations.yaml` | `/config/automations.yaml` | Current price and price-schedule publishers, SBT full-energy estimate, price notifications |
| `ui-helpers.yaml` | UI helpers (config entries) | SBT charge/discharge power templates, SBT energy integrals, current discharge plan, `input_number.sbt_battery_full_energy_wh` |
| `shed-forecast-package.yaml` | `/config/automations.yaml` | `shed_publish_pv_forecast` automation |
| `shed_forecast.py`, `shed_forecast_core.py` | `/config/pyscript/shed_forecast.py`, `/config/pyscript/modules/shed_forecast_core.py` | Shed PV forecast producer |
| `shed-energy.yaml` | `/config/templates.yaml` + UI integral helper | Shed inverter corrected power and delivery |
| `sil-planner-shadow-pyscript.py`, `sil-planner-shadow-core.py` | `/config/pyscript/sil_planner_shadow.py`, `/config/pyscript/modules/sil_planner_shadow_core.py` | v2 price-schedule publisher and production/test comparison entities |
| `sil_auto2.py`, `sil_auto2_{core,dispatch,prices}.py` | `/config/pyscript/sil_auto2.py` and the three corresponding files under `/config/pyscript/modules/` | Auto2 simulation, price comparison and live planner status |
| `sil_auto2_inputs.py` | `/config/pyscript/sil_auto2_inputs.py` | Optional Auto2 target, margin, demand profile and forecast corrections for both ESPs |
| `victron-display.yaml` | `/config/templates.yaml` | Victron display helpers |
| `dashboard-overview-home.yaml` | `.storage/lovelace.lovelace`, view `default_view` | Overview Home view including the 36 h discharge plan with solar forecast |
| `dashboard-overview-power.yaml` | `.storage/lovelace.lovelace`, view `preise` | Overview Power view |
| `dashboard-power-home.yaml` | `.storage/lovelace.dashboard_power`, view 0 | Power dashboard Home view |

The "PV-Prognose" series on Home and Power uses `sensor.shed_pv_forecast_status`
independently of the battery and charge plan. Deploy `shed_forecast.py` first.
Its `forecast_w` array starts at `forecast_start` (UTC seconds) and contains
15-minute offers with the calibration factor applied once. With no calibration
the factor is one. Missing slots stay empty and an explicit zero remains 0 W.
Each published quarter hour is shown until its original end, even during
publisher silence. After one hour the status card shows the last publication
time. Recorded snapshots also cover elapsed slots during gaps between updates.
SiL keeps a complete received forecast in memory for its original coverage
(up to 36 hours). A restart requires a new complete delivery. No interval is
extended or shifted. Charge and discharge curves require their own valid plans.

Both Overview charts keep the last valid battery and storage projections
through their original quarter hours, up to 36 hours. They use the MQTT
attributes even during an outage. If an unavailable entity loses its attributes
on restart, the chart checks that entity's recorder history. A newer invalid
or expired plan supersedes older records. The current discharge helper uses
the covered slot directly from the MQTT attributes and needs no recorder.
Missing data stays unavailable. An explicit zero remains 0 W.

Update the existing **SIL Current Discharge Plan** helper's availability and
state templates together with both Overview views. Apply the two plan sensor
definitions from `mqtt-discovery.json` without `expire_after`. The status card
uses the controller's planning state to distinguish a displayed plan from a
confirmed active or held plan. After 180 seconds without a current status
it stops confirming execution. This status timeout leaves the curves intact.

Both Overview charts use a fixed 0–2040 W scale for PV forecast and PV held
for storage (1840 Wp installed plus 200 W), a separate 0–1000 W scale for
battery discharge, and an automatic scale for both price series. These limits
affect the display only. Revisit the PV scale if the array rating changes.
Below 768 CSS pixels, both charts hide the two watt axes to make room
for the plot. The price axis and all five series remain visible. Keep
the axis order (price, battery, PV) aligned with the responsive override.

Background documents: `shed-migration.md` (PV forecast pipeline),
`sil-planner-shadow-readme.md` (price adapter and comparison entities),
`victron-display.md`.

## Auto2 planner and parallel trial

Select **Auto2** in the existing SIL operating mode selector to run the
planner directly on firmware 5.13.0 or later. Select **Automatik** to return
to classic Auto and resume the parallel trial. The ESP confirms each mode
before the selector displays it. The comparison belongs only in the first
stack of `dashboard-power/0`. Keep both Overview views independent of Auto2.

The observer reads the existing HA entities every minute, maintains
`sensor.sil_auto2_plan`, `sensor.sil_auto2_status`,
`sensor.sil_auto2_comparison` and its own HA data file. While Auto2 runs
on the ESP, only its actual plan is shown. The comparison pauses to avoid
comparing the same planner with itself. Live charge valuation uses changes
in measured available AC energy. Energy with an unknown starting price or
a measurement gap remains unpriced. On return to classic Auto the observer
starts a new pair from measured stock and a new confirmed generation.

Install `sil_auto2_inputs.py` under `/config/pyscript/` alongside the
observer. It sends optional observations to `SolarLimiter/Input/Auto2`
and the isolated `SolarLimiterTest/Input/Auto2` using QoS 0 without retain.
Each v1 JSON packet contains Unix time `r`, target percent `target`,
minimum advantage in ct/kWh `margin`, three signed forecast corrections
`b` in micro-EUR/kWh and 96 rolling quarter-hour estimates `load` in W.
The ESP repeats this demand profile for the last 12 hours. The current
quarter uses measured household demand. The ESP retains the last complete
input in RAM and starts with 80%, 5 ct/kWh, no bias and 900 W on reboot.
The ESP calculates both power curves itself. These packets cannot select a
mode or command an inverter output. Apply the updated select discovery
from `mqtt-discovery.json` only after verifying firmware support.

Install the three modules first, then the input publisher and observer.
Reload `file.sil_auto2_inputs` and then `file.sil_auto2` via `pyscript.reload`.
In classic Auto check for a fresh `ready` status, `paired` true and 144 plan
slots. Check that the input timestamps advance. With Auto2 selected on the
test ESP, confirm that `Planning/Assessment` reports `auto2_v1` and that
`auto2Received` matches the latest input timestamp. To undo the
installation, confirm classic Auto, restore the previous selector, remove
this stack, take both scripts out of the Pyscript directory, unload their
contexts and remove the three private modules. Keep
the comparison data separate from configuration backups and Git.

### Reading the comparison

- The buttons call `pyscript.sil_auto2_adjust` for both the simulation
  and the real Auto2 planner. Classic Auto ignores these settings.
  The target defaults to 80% (10–100%, steps of five percentage points,
  at least the active reserve). The margin defaults to 5 ct/kWh (0–20,
  steps of one). Changes affect future decisions. Totals span settings.
- The signed chart shows planned discharge in AC W above zero and charging
  in DC W below zero. Each plan covers 36 hours in UTC quarters. Auto2
  estimates demand from up to seven prior observations of the local
  quarter, initially 900 W. It uses current load and PV for the first slot.
  Missing PV forecasts earn no recharge credit.
- Both replays start with the same usable energy. Assume 51.38 V, 90%
  efficiency each way, a 100 W load offset and a 1,800 W charge limit.
  Apply the observed inverter limit and reserve thresholds. Only PV left
  after usable direct output has zero opportunity cost and can charge
  beyond the target. No grid charging or export revenue is assumed.
- Diverting directly usable PV at 18 ct/kWh costs 20 ct per deliverable
  kWh. At a 5 ct margin, it needs a later use above 25 ct/kWh. A backward
  pass allocates future demand and recharge opportunities. During discharge,
  competing future uses determine how much to keep. Historical cost is
  recorded in a FIFO inventory per quarter, with unknown starting energy
  separate. The displayed average excludes energy without a known price.
- Each minute settles the preceding decision. The two models see the same
  demand and measured PV. Only complete paired quarters enter the day,
  seven-day and 42-day windows. The real reference uses sampled demand
  minus corrected inverter output. It is an estimate, not a utility bill.
  The benefit adds the difference in stock changes valued at the next
  24-hour average tariff to Auto minus Auto2 import cost. Positive values
  favor Auto2. Wear at 5 ct per discharged kWh is a separate sensitivity.
  Night means 20:00–06:00 local time. Clipped solar production is unobserved.
- Missing telemetry can keep the last plan through its original expiry.
  Estimated intervals earn no savings. A veto blocks simulation. On restart
  the model initializes from measured energy again. The HA file
  `/config/data/sil_auto2/comparison.json` retains daily aggregates, demand
  profile, price evidence and settings. Plans and virtual batteries stay in
  memory. The gap counter starts at each initialization.

### Forecast calibration

Auto2 matches the first forecast in each 12-hour lead band to the first
confirmed market price for that same UTC quarter. A separate count uses the
last forecast observed within one hour before confirmation. This measures
publication changes, independently of time to delivery. The optional initial
import reads nine days of the production price sensor from Recorder.

The price table compares mean absolute errors in ct/kWh on the same pairs.
Raw is unchanged, old uses the configured positive percentage on the absolute
forecast and test uses a prospective candidate (raw during warmup). The
candidate shrinks the median of daily median errors toward zero and limits it
to ±3 ct/kWh. It needs at least 32 pairs across five qualifying delivery days.
The last column shows the applied correction. It remains zero until the
candidate beats raw overall and on a majority of qualifying evaluation days
(at least 16 tests and three days). Keep three previous weeks plus published
current and future delivery days. Only open forecasts receive corrections.
The separate retail tariff adjustment is applied once.

## Required integrations

- MQTT (broker shared with SIL and SBT).
- EPEX Spot (`sensor.epex_spot_data_total_price_2`, Energyforecast.de source).
  The provider token stays in the HA config entry only.
- Forecast.Solar entry "Shed" (damping 0/0).
- Pyscript with `allow_all_imports` and `hass_is_global`.
- HACS frontend cards: `apexcharts-card`, `mini-graph-card`,
  `sunsynk-power-flow-card`.

The Shed producer follows the single PV plane configured in Forecast.Solar,
including changes to inclination, azimuth or installed power. It validates these
values rather than requiring historical constants. On a geometry change (or the
first upgrade from an unbound ledger), it preserves the old ledger as
`/config/data/shed_forecast/ledger.geometry-<previous-session>.json` and starts
fresh calibration references. Unchanged geometry preserves existing references.

## Installing discovery entities

Publish each entry of `mqtt-discovery.json` retained to its topic, for example:

```powershell
mosquitto_pub -h <broker> -u <user> -P <password> -r -t "<topic>" -m "<json payload>"
```

Do not additionally define the same entities in YAML, or HA creates
duplicates with a `_2` suffix.

## Tests

```powershell
python docs/home-assistant/test_shed_forecast_core.py
node docs/home-assistant/test_pv_display.js
node docs/home-assistant/test_auto2_display.js
python -m unittest discover -s test/host -p "sil_auto2_*test.py"
python test/host/auto2_discovery_test.py
python docs/home-assistant/test_victron_display.py
python test/host/ha_forecast_integrals_test.py
```
