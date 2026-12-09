# Laadpaal.io integration for Home Assistant

[![Validate with HACS](https://github.com/inukiwi/ha-laadpaal-io/actions/workflows/validate.yaml/badge.svg)](https://github.com/inukiwi/ha-laadpaal-io/actions/workflows/validate.yaml)
[![Validate with hassfest](https://github.com/inukiwi/ha-laadpaal-io/actions/workflows/hassfest.yaml/badge.svg)](https://github.com/inukiwi/ha-laadpaal-io/actions/workflows/hassfest.yaml)
[![Lint and Test](https://github.com/inukiwi/ha-laadpaal-io/actions/workflows/lint.yaml/badge.svg)](https://github.com/inukiwi/ha-laadpaal-io/actions/workflows/lint.yaml)
[![GitHub Release](https://img.shields.io/github/v/release/inukiwi/ha-laadpaal-io)](https://github.com/inukiwi/ha-laadpaal-io/releases)
[![License: MIT](https://img.shields.io/github/license/inukiwi/ha-laadpaal-io)](LICENSE)

## About this repo
### English
This integration provides real-time status updates for charging stations in The Netherlands by using data from [DOT-NL by NDW](https://www.ndw.nu/dataportalen/dot-nl). It is created to monitor the availability of nearby or specific charging stations within your dashboards without needing to check external apps constantly. With these sensors you also automate notifications for when a chargepoint becomes available so you can charge your EV.

### Dutch
Deze integratie biedt real-time statusupdates voor laadpalen in Nederland via de data van [DOT-NL van het NDW](https://www.ndw.nu/dataportalen/dot-nl). Het is gemaakt om de beschikbaarheid van nabijgelegen of specifieke laadstations direct in je dashboards te monitoren, zonder constant externe apps te hoeven checken. Met deze sensoren kan je ook meldingen automatiseren voor wanneer een laadpunt beschikbaar komt, zodat je je EV kunt opladen.

> Version 2.0.0 and onwards directly fetch the data from DOT-NL. Versions below 2.0.0 still use the old Laadpaal.io APIs
>
> Vanaf versie 2.0.0 gebruikt deze integratie direct DOT-NL data. Versies lager dan 2.0.0 maken nog gebruik van de Laadpaal.io API's.

## Notes about data freshness
### English
The data is retrieved from DOT-NL every 5 minutes by default, but this data can be outdated depending on the charging station. The NDW depends on charging providers to supply the information and not every provider has a direct connection as of this moment, causing some charging stations to only be refreshed every 6 hours.

### Dutch
De data wordt standaard elke 5 minuten opgehaald vanuit DOT-NL, maar deze data kan afhankelijk van de laadpaal enigszins verouderd zijn. Het NDW is afhankelijk van de laadpaalaanbieders en nog niet elke aanbieder heeft een directe koppeling, waardoor sommige laadpalen alleen elke 6 uur worden bijgewerkt.

---

## Installation

I recommend installing it through the Home Assistant Marketplace.

### Installing via Marketplace
[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=inukiwi&repository=ha-laadpaal-io)

Use this button or follow the steps below.
1. Go to **Settings** -> **Marketplace**.
1. Click on **Add from link** in the top right corner and paste the link of this repository (https://github.com/inukiwi/ha-laadpaal-io).
1. Search for **Laadpaal.io** and download it.

### Manual Installation
1. Download the source code of this repository.
2. Copy the `custom_components/laadpaal_io` folder to the `custom_components` folder in your Home Assistant configuration directory.
3. **Restart** your Home Assistant instance.

---

## Setup the Integration

1. Go to **Settings** -> **Devices & Services**.
1. Click **Add Integration**.
1. Search for **Laadpaal.io**.
1. **Location Selection**: Use the map selector to pick the approximate location of your charging station.
1. **Station Selection**: Select your specific charging station from the list of nearby locations found within a 100m radius.
1. You're all set!

You can update the selected charging station at any time via **Settings -> Devices & services -> Laadpaal.io -> Reconfigure**.

---

## Functionality

### Binary Sensors
- **Charging station available**: A general sensor that turns 'On' if there are any available charge points at the selected location.

### Sensors
- **Available charge points**: A numeric sensor that tracks the total number of free charging spots at the station.

### Status per charge point (optional)
Enable **Status per charge point** via **Settings -> Devices & services -> Laadpaal.io -> Configure** to get a binary sensor per charge point (EVSE). It is `on` when the charge point is available and has the OCPI status (`AVAILABLE`, `CHARGING`, `OUTOFORDER`, ...), EVSE ID and physical reference as attributes.

The DOT-NL GeoJSON API only reports totals per connector type, so this data comes from the nationwide [NDW OCPI export](https://opendata.ndw.nu). That export contains every charging location in The Netherlands (about 16 MB compressed, ~190 MB of JSON), so it is not polled on an interval. It is only downloaded when the availability of a charging station with this option enabled changes in a way that the DOT-NL totals cannot explain (for example a charge point becoming occupied), plus once at startup and every 6 hours as a fallback. One download serves all stations and is decoded location by location to keep memory usage low.

Schakel **Status per laadpunt** in via **Instellingen -> Apparaten en diensten -> Laadpaal.io -> Configureren** voor een binaire sensor per laadpunt. Deze data komt uit de landelijke OCPI-export van het NDW (ongeveer 16 MB), Die wordt niet periodiek opgehaald, maar alleen als de beschikbaarheid van een laadpaal met deze optie verandert op een manier die de totalen van DOT-NL niet verklaren (bijvoorbeeld een laadpunt dat bezet raakt), plus bij opstarten en elke 6 uur als vangnet. Eén download geldt voor alle laadpalen.

---

## Technical Details
- **IoT Class**: Cloud Polling
- **Domain**: `laadpaal_io`
- **Platforms**: Binary Sensor, Sensor
