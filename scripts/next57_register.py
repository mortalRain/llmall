"""Register routes inside the dedicated Nacos fixture."""
import json
from time import sleep
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ports = {"user":8084, "shop":8080, "trade":8080, "promotion":8080, "pay":8086, "item":8081}
paths = {"user":"/users/**", "shop":"/shops/**", "trade":"/orders/**",
         "promotion":"/vouchers/**", "pay":"/pay-orders/**", "item":"/items/**"}
routes = [{"id": name, "uri":f"http://{name}:{ports[name]}",
           "predicates":[{"name":"Path","args":{"_genkey_0":path}}]} for name,path in paths.items()]
data = urlencode({"dataId":"gateway-routes.json","group":"DEFAULT_GROUP","type":"json","content":json.dumps(routes)}).encode()
for attempt in range(40):
    try:
        with urlopen(Request("http://nacos:8848/nacos/v1/cs/configs", data=data), timeout=2) as response:
            if response.read() == b"true":
                break
    except OSError:
        sleep(1)
else:
    raise SystemExit("NEXT57 Nacos routes unavailable")
