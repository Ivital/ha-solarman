#!/usr/bin/env bash
# Diagnostic only. No deployment, configuration, credentials or service changes.
set -Eeuo pipefail
umask 077
REPORT="$HOME/RAKURS-V170-AUTONOMOUS-WEATHER-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$REPORT") 2>&1
trap 'rc=$?; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
echo "=== CURRENT AUTOMATIC ACQUISITION ==="
for unit in rakurs-poller.service rakurs-decoder.service rakurs-nasa-daily.timer rakurs-nasa-weekly.timer rakurs-cams-daily.timer rakurs-pv-hourly.timer; do
  printf '%s ' "$unit"
  systemctl show "$unit" -p LoadState -p ActiveState -p UnitFileState --value | paste -sd ' ' -
done
systemctl list-timers --all 'rakurs-*' --no-pager
echo "=== NOAA PUBLIC SFLUX SOURCE ==="
timeout 65s /usr/bin/python3 -B - <<'PY'
import io,json,math,time
from datetime import datetime,timedelta,timezone
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler
from urllib.parse import urlencode
from urllib.error import HTTPError,URLError
from tempfile import TemporaryFile
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kw): return None
try:
    import eccodes as ec
except ImportError:
    ec=None
print("ECCODES="+("AVAILABLE" if ec else "MISSING"),flush=True)
# Yesterday's published run, two adjacent hours for step semantics.
# Fixed coarse public region; no site coordinates, API credentials or DB access.
day=(datetime.now(timezone.utc)-timedelta(days=1)).strftime("%Y%m%d")
opener=build_opener(NoRedirect(),ProxyHandler({}))
def emit(k,v): print(k,json.dumps(v,ensure_ascii=False,default=str),flush=True)
success=0
for hour in (9,10):
    if hour==10: time.sleep(10)
    q={"dir":f"/gfs.{day}/00/atmos","file":f"gfs.t00z.sfluxgrbf{hour:03d}.grib2",
       "lev_surface":"on","lev_2_m_above_ground":"on",
       **{"var_"+k:"on" for k in ("TMP","DSWRF","VBDSF","VDDSF","NBDSF","NDDSF")},
       "subregion":"","leftlon":"30","rightlon":"36","toplat":"50","bottomlat":"46"}
    url="https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_sflux.pl?"+urlencode(q)
    try:
        with opener.open(Request(url,headers={"User-Agent":"RAKURS/1.0 public-weather-source-probe","Accept":"application/octet-stream"}),timeout=18) as response:
            data=response.read(8_000_001)
    except (HTTPError,URLError,TimeoutError) as exc:
        emit("NOAA_REQUEST_FAILED",{"lead":hour,"type":type(exc).__name__,"http_status":getattr(exc,"code",None)})
        continue
    if len(data)>8_000_000 or not data.startswith(b"GRIB"):
        emit("NOAA_RESPONSE_REJECTED",{"lead":hour,"bytes":len(data)})
        continue
    # Verify GRIB2 message framing before trusting the response.
    pos=0;messages=0
    while pos<len(data):
        if data[pos:pos+4]!=b"GRIB" or data[pos+7:pos+8]!=b"\x02" or len(data)-pos<16:
            raise ValueError("Invalid GRIB2 header")
        n=int.from_bytes(data[pos+8:pos+16],"big")
        if n<20 or pos+n>len(data) or data[pos+n-4:pos+n]!=b"7777":
            raise ValueError("Invalid GRIB2 message size")
        pos+=n;messages+=1
    emit("NOAA_GRIB",{"cycle":day+"T00Z","lead":hour,"bytes":len(data),"messages":messages})
    success+=1
    if ec:
        with TemporaryFile() as stream:
            stream.write(data);stream.seek(0)
            while (g:=ec.codes_grib_new_from_file(stream)) is not None:
                try:
                    row={}
                    for k in ("discipline","parameterCategory","parameterNumber","shortName","name","units","typeOfLevel","level","stepType","startStep","endStep","dataDate","dataTime","validityDate","validityTime","gridType","numberOfPoints"):
                        try: row[k]=ec.codes_get(g,k)
                        except ec.CodesInternalError: row[k]=None
                    # Regional midpoint only, not the installation location.
                    nearest=ec.codes_grib_find_nearest(g,48.0,33.0)[0]
                    row["regional_sample"]={k:float(nearest[k]) for k in ("lat","lon","value")}
                    emit("GRIB_FIELD",row)
                finally:
                    ec.codes_release(g)
print("NOAA_DOWNLOAD="+("PASS" if success==2 else "INCOMPLETE"))
print("NOAA_DECODER="+("AVAILABLE" if ec else "NEEDS_PACKAGE"))
print("NOAA_OPERATIONAL_FORECAST=NOT_ACTIVATED")
print("MYSQL_WRITES=0 MODBUS_COMMANDS_SENT=0 CONFIG_WRITES=0")
PY
