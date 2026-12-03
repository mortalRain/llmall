"""Create a loopback-only NEXT56 trade fixture using the locally built Java services."""
import argparse
import ipaddress
import json
import os
import secrets
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PORTS = {"user": 8084, "trade": 8085, "pay": 8086, "shop": 8087, "promotion": 8088, "item": 8081}
INIT = [
    "merged/00-create-databases.sql", "llmall-user.sql", "llmall-item.sql", "llmall-cart.sql",
    "llmall-trade.sql", "llmall-pay.sql", "merged/01-undo-log-all.sql", "merged/02-shared-infra.sql",
    "merged/10-shop.sql", "merged/55-seed-core-shops.sql", "merged/11-item-alter.sql",
    "merged/20-promotion.sql", "merged/21-user-alter.sql", "merged/04-balance-flow.sql",
    "merged/05-shop-message-log.sql", "merged/22-user-time-default.sql", "merged/31-order-alter.sql",
    "merged/32-shop-staff.sql", "merged/34-shop-favorite.sql", "merged/60-user-pay-password.sql",
    "merged/33-shop-staff-roles.sql", "merged/64-payment-recovery.sql", "merged/65-voucher-purchase.sql",
    "agent/next56/next56_campaign.sql",
]


def add_session_services(services, output, keytool):
    session_key = output.with_suffix(".jks").resolve()
    if session_key.exists():
        raise ValueError("Fixture keystore already exists")
    password = secrets.token_hex(14)
    subprocess.run(
        [keytool, "-genkeypair", "-alias", "llmall", "-keyalg", "RSA", "-keysize", "2048",
         "-validity", "7", "-dname", "CN=NEXT56 synthetic fixture", "-storetype", "JKS",
         "-keystore", str(session_key), "-storepass:env", "NEXT56_KEYTOOL_PASSWORD",
         "-keypass:env", "NEXT56_KEYTOOL_PASSWORD"],
        check=True, capture_output=True, env={**os.environ, "NEXT56_KEYTOOL_PASSWORD": password},
    )
    session = {"llmall.jwt.location": "file:/fixture-session.jks", "llmall.jwt.password": password}
    user = services["user"]
    spring = json.loads(user["environment"]["SPRING_APPLICATION_JSON"])
    user["environment"]["SPRING_APPLICATION_JSON"] = json.dumps({**spring, **session})
    session_mount = f"{session_key.as_posix()}:/fixture-session.jks:ro"
    user["volumes"].append(session_mount)

    jar = ROOT / "llmall-gateway/target/llmall-gateway.jar"
    if not jar.is_file():
        raise ValueError("Missing local gateway package")
    services["nacos"] = {
        "image": "nacos/nacos-server:v2.2.3", "pull_policy": "never", "networks": ["isolated"],
        "environment": {"MODE": "standalone", "JVM_XMS": "128m", "JVM_XMX": "256m", "JVM_XMN": "64m"},
        "labels": {"llmall.scope": "NEXT56_SYNTHETIC"},
    }
    services["gateway"] = {
        "image": "eclipse-temurin:11-jre",
        "command": ["java", "-XX:+UseSerialGC", "-Xmx160m", "-jar", "/fixture.jar"],
        "environment": {"NACOS_ADDR": "nacos:8848", "SPRING_CONFIG_LOCATION": "optional:file:/fixture-gateway/",
                        "SPRING_APPLICATION_JSON": json.dumps({
                            **session, "llmall.internal.token": spring["llmall.internal.token"],
                            "spring.application.name": "llmall-gateway",
                            "spring.cloud.nacos.config.server-addr": "nacos:8848",
                            "spring.cloud.nacos.discovery.enabled": False,
                            "spring.cloud.sentinel.enabled": False,
                            "spring.redis.host": "redis", "spring.redis.password": "",
                            "llmall.jwt.alias": "llmall", "llmall.jwt.tokenTTL": "30m",
                            "llmall.jwt.refreshTTL": "7d",
                            "llmall.auth.unsafeExcludePaths": ["/users/login"],
                        })},
        "volumes": [f"{jar.as_posix()}:/fixture.jar:ro", session_mount],
        "networks": ["isolated"], "pull_policy": "never", "labels": {"llmall.scope": "NEXT56_SYNTHETIC"},
    }


def add_trade_mq_plugin(service):
    plugin = ROOT / "docker/mq-plugins/rabbitmq_delayed_message_exchange-3.12.0.ez"
    service["volumes"] = [f"{plugin.as_posix()}:/opt/rabbitmq/plugins/{plugin.name}:ro"]
    service["entrypoint"] = ["/bin/sh", "-ec",
                             "rabbitmq-plugins enable --offline rabbitmq_delayed_message_exchange; "
                             "exec docker-entrypoint.sh rabbitmq-server"]


def manifest(subnet, output, keytool):
    db_password, internal, service_token, mq_password = (secrets.token_hex(24) for _ in range(4))
    topology = {
        f"llmall-{name}-service": [{"uri": f"http://{name}:{port}"}] for name, port in PORTS.items()
    }
    services = {
        "db": {
            "image": "mysql:8.0.27",
            "environment": {"MYSQL_ROOT_PASSWORD": db_password, "MYSQL_ROOT_HOST": "%", "TZ": "Asia/Shanghai"},
            "command": ["--default-time-zone=+08:00", "--mysqlx=OFF", "--innodb-buffer-pool-size=64M"],
            "volumes": ["mysql:/var/lib/mysql"] + [
                f"{(ROOT / 'sql' / sql).as_posix()}:/docker-entrypoint-initdb.d/{number:02}.sql:ro"
                for number, sql in enumerate(INIT)
            ],
            "healthcheck": {
                "test": ["CMD-SHELL", "MYSQL_PWD=$$MYSQL_ROOT_PASSWORD mysql --protocol=tcp -uroot -e 'SELECT 1'"],
                "start_period": "35s", "interval": "3s", "timeout": "3s", "retries": 35,
            },
        },
        "redis": {"image": "redis:7.2"},
        "mq": {
            "image": "rabbitmq:3.11-management",
            "environment": {"RABBITMQ_DEFAULT_USER": "fixture", "RABBITMQ_DEFAULT_PASS": mq_password},
        },
    }
    spring = {
        "spring.cloud.nacos.discovery.enabled": False,
        "spring.cloud.nacos.config.enabled": False,
        "spring.cloud.sentinel.enabled": False,
        "feign.sentinel.enabled": False,
        "spring.cloud.discovery.client.simple.instances": topology,
        "spring.config.additional-location": "optional:file:/fixture-config/",
        "llmall.db.host": "db",
        "llmall.db.pw": db_password,
        "llmall.redis.host": "redis",
        "spring.redis.host": "redis",
        "spring.redis.password": "",
        "spring.rabbitmq.host": "mq",
        "spring.rabbitmq.username": "fixture",
        "spring.rabbitmq.password": mq_password,
        "spring.rabbitmq.virtual-host": "/",
        "llmall.internal.token": internal,
        "llmall.internal.service-token": service_token,
    }
    for name in PORTS:
        module = f"llmall-{name}-service"
        jar = ROOT / module / "target" / f"{module}.jar"
        if not jar.is_file():
            raise ValueError(f"Missing local package: {module}")
        services[name] = {
            "image": "eclipse-temurin:11-jre",
            "command": ["java", "-XX:+UseSerialGC", "-Xmx192m", "-jar", "/fixture.jar"],
            "environment": {
                "TZ": "Asia/Shanghai", "SPRING_CLOUD_BOOTSTRAP_ENABLED": "false",
                "SPRING_APPLICATION_JSON": json.dumps(spring),
            },
            "volumes": [f"{jar.as_posix()}:/fixture.jar:ro"] + [
                f"{(ROOT / 'nacos-config' / name).as_posix()}:/fixture-config/application-{tag}.yaml:ro"
                for tag, name in (("shared-jdbc", "shared-jdbc.yaml"), ("shared-mybatis", "shared-mybatis.yaml"),
                                  ("shared-mq", "shared-mq.yaml"), ("shared-log", "shared-log.yaml"))
            ],
            "depends_on": {"db": {"condition": "service_healthy"}, "redis": {"condition": "service_started"},
                           "mq": {"condition": "service_started"}},
        }
        services[name]["environment"]["SPRING_PROFILES_INCLUDE"] = "shared-jdbc,shared-mybatis,shared-mq,shared-log"
    services["promotion"]["environment"]["LLMALL_PROMOTION_NEXT56_ISOLATED_CAMPAIGN_ENABLED"] = "true"
    for config in services.values():
        config.update(pull_policy="never", networks=["isolated"], labels={"llmall.scope": "NEXT56_SYNTHETIC"})
    add_trade_mq_plugin(services["mq"])
    seed = ROOT / "scripts/next56/seed_trade_fixture.sql"
    services["db"]["volumes"].append(f"{seed.as_posix()}:/docker-entrypoint-initdb.d/99-fixture.sql:ro")
    add_session_services(services, output, keytool)
    isolated = {"internal": True, "ipam": {"config": [{"subnet": str(subnet)}]}}
    return {"services": services, "volumes": {"mysql": {}}, "networks": {"isolated": isolated}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--subnet", required=True, type=ipaddress.IPv4Network)
    parser.add_argument("--keytool", default="keytool")
    options = parser.parse_args()
    if options.output.exists():
        raise SystemExit("Fixture manifest already exists")
    ready = manifest(options.subnet, options.output, options.keytool)
    with options.output.open("x", encoding="utf-8") as file:
        json.dump(ready, file, indent=2)
