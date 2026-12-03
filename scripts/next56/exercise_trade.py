"""Exercise the native trade APIs against the NEXT56 internal Compose network."""
import argparse
import json
import time
import urllib.error
import urllib.request
import uuid


GATEWAY = "http://gateway:8080"


def call(method, path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["authorization"] = token
    wire = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(GATEWAY + path, data=wire, headers=headers, method=method),
                                    timeout=10) as response:
            data = response.read()
            return json.loads(data) if data.strip() else None
    except urllib.error.HTTPError as error:
        message = error.read(400).decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {path} returned {error.code}: {message}") from None


def login(name):
    user = call("POST", "/users/login", {"username": name, "password": "123456"})
    return user["accessToken"]


def require_order(order_id, user, status, attempts=24):
    for _ in range(attempts):
        order = call("GET", f"/orders/{order_id}", token=user)
        if order.get("status") == status:
            return order
        time.sleep(0.5)
    raise RuntimeError(f"Order {order_id} did not reach status {status}: {order.get('status')}")


def run(voucher_id, shop, *, item_id="560101", owner=None, verify_balances=False):
    owner = owner or login("next56-fixture-owner")
    witnesses = []
    for index, action in enumerate(("redeem", "refund"), 1):
        shopper = login(f"next56-fixture-buyer{index}")
        if verify_balances:
            before = call("GET", "/users/me", token=shopper)["balance"]
            claim_cost = int(call("GET", f"/vouchers/{voucher_id}", token=shopper)["payValue"])
        request_id = str(uuid.uuid4())
        claim_path = f"/vouchers/{voucher_id}/receive"
        claim_command = {"pw": "888888", "requestId": request_id}
        coupon_id = str(call("POST", claim_path, claim_command, shopper))
        if str(call("POST", claim_path, claim_command, shopper)) != coupon_id:
            raise RuntimeError("Voucher request replay changed the instance")
        order_command = {
            "paymentType": 3, "userVoucherId": coupon_id, "clientToken": str(uuid.uuid4()),
            "details": [{"itemId": item_id, "num": 1}],
        }
        order_id = str(call("POST", "/orders", order_command, shopper))
        order = require_order(order_id, shopper, 1)
        payment = call("POST", "/pay-orders", {
            "bizOrderNo": order_id, "amount": order["totalFee"], "payChannelCode": "balance",
            "payType": 5, "orderInfo": "NEXT56 synthetic package",
        }, shopper)
        call("POST", f"/pay-orders/{payment}", {"pw": "888888"}, shopper)
        paid = require_order(order_id, shopper, 2)
        if verify_balances:
            after_payment = call("GET", "/users/me", token=shopper)["balance"]
            if before - after_payment != claim_cost + order["totalFee"]:
                raise RuntimeError("Claim and order balances do not reconcile")
        if action == "redeem":
            call("POST", "/orders/verify", {"verifyCode": paid["verifyCode"], "shopId": shop}, owner)
            final = require_order(order_id, shopper, 7)
        else:
            call("POST", f"/orders/{order_id}/refund", token=shopper)
            final = require_order(order_id, shopper, 5)
        coupon = call("GET", f"/vouchers/my/{coupon_id}", token=shopper)
        expected_voucher_status = 2 if action == "redeem" else 1
        if coupon["status"] != expected_voucher_status or str(coupon.get("orderId")) != order_id:
            raise RuntimeError(f"{action}: voucher status or order binding did not match the trade contract")
        witnesses.append({
            "scenario": action, "voucherId": voucher_id, "userVoucherId": coupon_id,
            "orderId": order_id, "paymentId": str(payment), "amountCents": order["totalFee"],
            "finalOrderStatus": final["status"], "finalVoucherStatus": coupon["status"],
            "finalVoucherOrderId": coupon.get("orderId"),
        })
        if verify_balances:
            after = call("GET", "/users/me", token=shopper)["balance"]
            expected = claim_cost + (order["totalFee"] if action == "redeem" else 0)
            if before - after != expected:
                raise RuntimeError("Final synthetic balance does not reconcile")
            witnesses[-1]["balanceWitness"] = {"before":before,"afterPayment":after_payment,"after":after,
                                               "claimCents":claim_cost,"netDebitCents":expected}
    return witnesses


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--voucher", required=True)
    parser.add_argument("--shop", required=True)
    options = parser.parse_args()
    print(json.dumps(run(options.voucher, options.shop), indent=2))
