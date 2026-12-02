"""Accept only the reviewed web unit or its exact V59 cache-drop-in layout."""
from pathlib import Path
import sys

CACHE_LINES=b"CacheDirectory=rakurs-weather\nCacheDirectoryMode=0750\n"
WEATHER_DROPIN=b"[Service]\n"+CACHE_LINES

def web_unit_matches(reference: bytes, installed: bytes) -> bool:
    if installed == reference:
        return True
    return (reference.count(CACHE_LINES)==1
            and installed==reference.replace(CACHE_LINES,b"",1))

def main():
    if len(sys.argv)==2 and sys.argv[1]=="--weather":
        valid=sys.stdin.buffer.read()==WEATHER_DROPIN
    elif len(sys.argv)==2:
        valid=web_unit_matches(Path(sys.argv[1]).read_bytes(),sys.stdin.buffer.read())
    else:
        return 2
    if not valid:
        print("Unreviewed V66 unit or weather drop-in difference",file=sys.stderr)
        return 1
    return 0

if __name__=="__main__":
    raise SystemExit(main())
