# RAKURS PV engineering profile (V61)

Optional administrator-provisioned file /etc/rakurs/pv-profile.json (root:rakurs,
0640). The web application is read-only; GET /api/v1/weather/pv-profile reports
validated values and their confirmation markers. There is no web write route.

The following is an illustrative scenario, not verified hardware inventory.
An administrator must explicitly confirm physical fields against measurements,
nameplates or installation documentation. DC and AC values remain null until
confirmed. PR, albedo, NOCT and temperature coefficient are model parameters.

```json
{
  "version": 1,
  "arrays": [
    {"slot": 1, "tilt": 60, "azimuth": 220, "kwp": null, "ac_limit_kw": null, "performance_ratio": 0.8, "confirmed": []},
    {"slot": 2, "tilt": 60, "azimuth": 220, "kwp": null, "ac_limit_kw": null, "performance_ratio": 0.8, "confirmed": []}
  ],
  "albedo": 0.2,
  "noct_c": 45,
  "gamma_per_c": -0.0035
}
```

After deployment, from the trusted installed code, check a JSON file before
publishing it:

```sh
cd /opt/rakurs
sudo /usr/bin/python3 -B -m standalone.pv_profile --check < profile.json
sudo /usr/bin/python3 -B -m standalone.pv_profile --apply < profile.json
sudo /usr/bin/python3 -B -m standalone.pv_profile --show
```

Apply is explicit, atomic and validates the directory, existing file and lock.
Do not place credentials in the engineering profile. The profile is not
inverter configuration: it never changes hardware or writes MySQL. Browser
scenario inputs override profile defaults for an individual calculation and
do not persist. An enabled independent PV forecast uses the saved profile;
it still requires separate provider authorization. No new external requests
are enabled by publishing a profile. Retain a backup of the old profile
before changing it.
