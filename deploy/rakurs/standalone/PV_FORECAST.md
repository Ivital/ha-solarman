# Independent PV forecast (V61)

MET Norway remains the existing weather provider. PV forecast is optional and
uses actual forecast global tilted irradiance from Open-Meteo, not cloud-cover
conversion. No new external request occurs until a separate root-owned
configuration is enabled and the forecast panel is opened.

Configuration path: /etc/rakurs/pv-forecast.json, root:rakurs mode 0640.
Coordinates are inherited from the approved existing solar_forecast.json.
Do not commit this configuration or credentials.

Supported providers:
- open_meteo_customer: requires an appropriate paid customer API key.
- open_meteo_noncommercial: requires explicit noncommercial eligibility,
  acceptance of terms and approval of external location sharing.

Example **disabled**, scenario parameters only (not verified hardware):

```json
{
  "enabled": false,
  "provider": "open_meteo_noncommercial",
  "terms_accepted": false,
  "external_location_sharing_approved": false,
  "noncommercial_use_confirmed": false,
  "arrays": [
    {"slot": 1, "tilt": 60, "azimuth": 220, "performance_ratio": 0.8, "kwp": null, "ac_limit_kw": null},
    {"slot": 2, "tilt": 60, "azimuth": 220, "performance_ratio": 0.8, "kwp": null, "ac_limit_kw": null}
  ]
}
```

Azimuth is north-clockwise in config and converted to south-zero for the API.
Missing DC capacity suppresses absolute generation; specific potential is
reported before AC clipping. Provider GTI is the preceding-hour mean in W/m².
Each result contains 48 whole future UTC intervals, with missing hours null.
Combined estimates use only common valid hours. No actual metered output,
snow/shading/BMS/grid constraints or calibrated forecast uncertainty are implied.

Shared disk cache and lock in /var/cache/rakurs-weather limit requests to
one batch (up to two provider calls) per three hours across Gunicorn workers.
Cache identity changes never bypass the limit. No credentials or coordinates
are serialized in the public response or stored in the forecast payload cache.
Use attribution to Open-Meteo and CC BY 4.0.

Documentation: https://open-meteo.com/en/docs and https://open-meteo.com/en/pricing

## Shared engineering profile

If /etc/rakurs/pv-profile.json exists, its validated array parameters take
precedence over legacy arrays in pv-forecast.json. Provider approval and key
remain separate. See PV_PROFILE.md. Missing profile preserves backwards
compatibility. Invalid profile fails closed. The forecast's GTI model retains
provider albedo, independent of the historical scenario albedo.
