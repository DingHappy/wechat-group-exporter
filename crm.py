"""Read only service group names and lead IDs. Never send transcripts or measurements."""
import http.client
import json
import re
import time

import api_key

HOST = "api.d.aisouls.com"
PATH = "/v1/graphql"
QUERY = """query ExporterGroups($where: auth_crm_leads_bool_exp!, $take: Int!) {
  leads: auth_crm_leads(where: $where, order_by: {id: asc}, limit: $take) {
    id service_group_name
  }
}"""
INVALID = "线上群名响应异常，请检查接口权限。"
NO_MATCH = "线上没有完全同名的群，潜客 ID 留空。"
DUPLICATE = "线上存在多个同名潜客，无法唯一匹配。"


class CrmError(RuntimeError):
    """Only user-facing, credential-free errors may cross the worker boundary."""


def credential(kind, secret):
    key = secret.strip()
    if kind not in ("bearer", "hasura") or not re.fullmatch(r"[!-~]{1,8192}", key):
        raise CrmError("请填写有效的 CRM 密钥，不要包含空格或换行。")
    return kind, key


def save(kind, secret):
    value = "\n".join(credential(kind, secret))
    api_key.write_credential(value.encode("ascii"), crm=True)


def configured():
    try:
        data = api_key.read_credential(crm=True)
        if not data:
            raise CrmError("请先配置独立的 CRM 密钥。")
        kind, key = data.decode("ascii").split("\n", 1)
        return credential(kind, key)
    except CrmError:
        raise
    except (ValueError, OSError, RuntimeError):
        raise CrmError("读取 CRM 密钥失败，请检查本机配置。") from None


def _request(auth, where, take):
    kind, key = credential(*auth)
    headers = {"Content-Type": "application/json"}
    if kind == "bearer":
        headers["Authorization"] = "Bearer " + key
    else:
        headers["x-hasura-admin-secret"] = key
    body = json.dumps({"query": QUERY, "variables": {"where": where, "take": take}})
    conn = http.client.HTTPSConnection(HOST, timeout=8)
    try:
        conn.request("POST", PATH, body.encode(), headers)
        response = conn.getresponse()
        if response.status != 200:
            raise CrmError(f"CRM 查询失败（HTTP {response.status}），请检查密钥和读取权限。")
        payload = json.loads(response.read(1024 * 1024))
        if not isinstance(payload, dict) or payload.get("errors"):
            raise CrmError("CRM 拒绝查询，请检查密钥、认证方式和群名读取权限。")
        rows = payload["data"]["leads"]
        if not isinstance(rows, list) or len(rows) > take:
            raise CrmError(INVALID)
        return rows
    except (ValueError, KeyError, TypeError, RecursionError):
        raise CrmError(INVALID) from None
    except (OSError, http.client.HTTPException):
        raise CrmError("无法连接 CRM，请检查网络后重试。") from None
    finally:
        conn.close()


def check(auth):
    _request(auth, {"service_group_name": {"_neq": ""}}, 1)


def groups(group=None):
    """Keyset pagination also works when a server role caps the number of rows."""
    auth = configured()
    names = {}
    after = 0
    deadline = time.monotonic() + 20
    while True:
        where = {"service_group_name": {"_eq": group} if group is not None else {"_neq": ""},
                 "id": {"_gt": after}}
        rows = _request(auth, where, 2 if group is not None else 200)
        if not rows:
            return names
        for row in rows:
            if not isinstance(row, dict):
                raise CrmError(INVALID)
            name, number = row.get("service_group_name"), row.get("id")
            if isinstance(number, str) and re.fullmatch("[0-9]{1,19}", number):
                number = int(number)
            if not isinstance(name, str) or type(number) is not int or not after < number < 2**63:
                raise CrmError(INVALID)
            after = number
            if group is not None and name != group:
                raise CrmError(INVALID)
            if not name.strip() or name != name.strip() or not name.isprintable() or len(name) > 240:
                continue
            names[name] = None if name in names else number
            if group is not None and names[name] is None:
                return names
        if time.monotonic() > deadline or len(names) > 10000:
            raise CrmError("线上清单过大或请求超时，未使用不完整的结果。")


def lookup(group):
    if not group or not group.strip() or group != group.strip() or len(group) > 240:
        raise CrmError("请核对完整群名。")
    results = groups(group)
    if group not in results:
        raise CrmError(NO_MATCH)
    if results[group] is None:
        raise CrmError(DUPLICATE)
    return results[group]
