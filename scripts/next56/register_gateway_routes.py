"""Register fixture-only Gateway route targets in the private Nacos instance."""
import json
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def main():
    ports = {"user": 8084, "shop": 8087, "trade": 8085, "pay": 8086, "promotion": 8088, "item": 8081}
    paths = {"user": "/users/**", "shop": "/shops/**,/shop-types/**,/merchant-agent/**",
             "trade": "/orders/**", "pay": "/pay-orders/**", "promotion": "/vouchers/**", "item": "/items/**"}
    routes = []
    for name, pattern in paths.items():
        # Gateway's dynamic loader expects RouteDefinition predicate objects, not shortcut strings.
        args = {f"_genkey_{i}": value for i, value in enumerate(pattern.split(","))}
        routes.append({"id": name, "uri": f"http://{name}:{ports[name]}",
                       "predicates": [{"name": "Path", "args": args}]})
    body = urlencode({"dataId": "gateway-routes.json", "group": "DEFAULT_GROUP",
                      "type": "json", "content": json.dumps(routes)}).encode()
    request = Request("http://nacos:8848/nacos/v1/cs/configs", data=body, method="POST")
    for _ in range(30):
        try:
            with urlopen(request, timeout=2) as reply:
                if reply.read() == b"true":
                    return
        except OSError:
            time.sleep(1)
    raise SystemExit("Fixture route registration did not succeed")


if __name__ == "__main__":
    main()
