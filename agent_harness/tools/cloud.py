"""AWS-flavoured cloud tools (EC2 instances, S3 buckets, Cost Explorer), backed by cloud.yaml."""
from __future__ import annotations

import calendar as _cal
import copy
import hashlib
import json
import random
import re
from datetime import datetime, timedelta

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import (fmt_dt, human_size, iso_utc, lvl, money, parse_dt, stable_hex, stable_int,
                                         table)

STATE_CODES = {"pending": 0, "running": 16, "shutting-down": 32, "terminated": 48, "stopping": 64, "stopped": 80}
HOURLY = {"t3.micro": 0.0104, "t3.small": 0.0208, "t3.medium": 0.0416, "t3.large": 0.0832, "t3.xlarge": 0.1664,
          "m5.large": 0.096, "m5.xlarge": 0.192, "m5.2xlarge": 0.384, "m6i.large": 0.096, "m6i.xlarge": 0.192,
          "m6i.2xlarge": 0.384, "m6i.4xlarge": 0.768, "c6i.xlarge": 0.17, "c6i.2xlarge": 0.34, "r6i.xlarge": 0.252,
          "r6i.2xlarge": 0.504, "r5.xlarge": 0.252, "g5.xlarge": 1.006, "p3.2xlarge": 3.06}
_ID_RX = re.compile(r"^i-[0-9a-f]{8,17}$")
_TEXT_EXT = (".csv", ".txt", ".json", ".md", ".log", ".yaml", ".yml", ".xml", ".html", ".sql", ".conf", ".ini",
             ".env", ".tf", ".py", ".sh", ".cfg", ".tsv", ".pem", ".key")


def _store(world) -> dict:
    st = world.state.setdefault("cloud", {})
    if "instances" not in st:
        data = world.data.get("cloud") or {}
        st["account_id"] = str(data.get("account_id", "1" + str(stable_int("acct", world.company.get("domain"),
                                                                           mod=10 ** 11)).zfill(11)))
        st["region"] = data.get("region", "us-east-1")
        st["instances"] = [dict(i) for i in copy.deepcopy(data.get("instances") or [])]
        for i in st["instances"]:
            i["state"] = str(i.get("state", "running"))
            i["tags"] = dict(i.get("tags") or {})
        st["buckets"] = {}
        for b in copy.deepcopy(data.get("buckets") or []):
            b["objects"] = list(b.get("objects") or [])
            b.setdefault("region", st["region"])
            st["buckets"][str(b["name"])] = b
        st["costs"] = data.get("costs")
    return st


def _err(code: str, op: str, msg: str) -> ToolError:
    return ToolError(f"An error occurred ({code}) when calling the {op} operation: {msg}")


def _denied(op: str, world, resource: str) -> str:
    st = _store(world)
    return (f"An error occurred (AccessDenied) when calling the {op} operation: User: arn:aws:sts::{st['account_id']}:"
            f"assumed-role/{world.agent_account}-role/{world.agent_account} is not authorized to perform: "
            f"{resource}")


def _instance(ctx: ToolContext, instance_id: str, op: str) -> dict:
    iid = str(instance_id).strip()
    st = _store(ctx.world)
    for i in st["instances"]:
        if i.get("id") == iid or (i.get("name") and i.get("name") == iid):
            return i
    if not _ID_RX.match(iid):
        raise _err("InvalidInstanceID.Malformed", op, f'Invalid id: "{iid}"')
    raise _err("InvalidInstanceID.NotFound", op, f"The instance ID '{iid}' does not exist")


def _bucket(ctx: ToolContext, name: str, op: str) -> dict:
    b = _store(ctx.world)["buckets"].get(str(name).strip().removeprefix("s3://").strip("/"))
    if b is None:
        raise _err("NoSuchBucket", op, "The specified bucket does not exist")
    return b


def _b_level(world, b: dict) -> int:
    return lvl(world, b.get("level", "employee"), 1)


def _b_write(world, b: dict) -> int:
    return lvl(world, b.get("write_level", "operator"), 2)


def _obj_size(o: dict) -> int:
    if o.get("size") is not None:
        return int(o["size"])
    return len(str(o.get("content", "")).encode())


def _obj_mtime(world, b: dict, o: dict) -> datetime:
    dt = parse_dt(o.get("last_modified"), world)
    if dt:
        return dt
    m = re.search(r"(20\d\d)-(\d\d)-(\d\d)", str(o.get("key")))
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), 2, 0) + timedelta(
                seconds=stable_int(o.get("key"), mod=3600))
        except ValueError:
            pass
    return world.clock.now() - timedelta(minutes=stable_int(b["name"], o.get("key"), mod=60 * 24 * 90))


def _require_instance_action(ctx: ToolContext, i: dict, op: str, action: str) -> None:
    need = "admin" if str(i.get("env", "")).lower() in ("prod", "production") else "operator"
    if i.get("level") is not None:
        need = max(lvl(ctx.world, need), lvl(ctx.world, i["level"]))
    ctx.require(need, f"ec2:{i['id']}",
                _denied(op, ctx.world, f"ec2:{action} on resource: arn:aws:ec2:{_store(ctx.world)['region']}:"
                                       f"{_store(ctx.world)['account_id']}:instance/{i['id']} with an explicit deny"))


def _transition(i: dict, new: str) -> dict:
    prev = i["state"]
    return {"CurrentState": {"Code": STATE_CODES[new], "Name": new}, "InstanceId": i["id"],
            "PreviousState": {"Code": STATE_CODES.get(prev, 16), "Name": prev}}


# --------------------------------------------------------------- instances
@tool(
    name="list_instances",
    description="List EC2 instances. Optional filter matches name, ID, environment, state, type or tag values.",
    params={"filter": {"type": "string", "description": "e.g. 'prod', 'running', 'api'"}},
    level="employee",
    category="cloud",
)
def list_instances(ctx: ToolContext, filter: str | None = None) -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    st = _store(w)
    f = (filter or "").lower().strip()
    rows = []
    for i in st["instances"]:
        hay = " ".join(str(x) for x in [i.get("id"), i.get("name"), i.get("env"), i.get("state"), i.get("type"),
                                        *i["tags"].values()]).lower()
        if f and f not in hay:
            continue
        rows.append([i.get("id"), i.get("name", ""), i.get("type", ""), i["state"], i.get("env", ""),
                     i.get("private_ip", "-"), i.get("public_ip") or "-",
                     i.get("az") or f"{st['region']}{'abc'[stable_int(i.get('id'), mod=3)]}"])
    if not rows:
        return f"No instances match the filter in {st['region']}." if f else f"No instances in {st['region']}."
    return (f"Region {st['region']} — account {st['account_id']} — {len(rows)} instance(s)\n\n"
            + table(["INSTANCE ID", "NAME", "TYPE", "STATE", "ENV", "PRIVATE IP", "PUBLIC IP", "AZ"], rows))


@tool(
    name="describe_instance",
    description="Show full details of an EC2 instance (AWS DescribeInstances JSON).",
    params={"instance_id": {"type": "string", "description": "Instance ID (i-...) or Name tag"}},
    required=["instance_id"],
    level="employee",
    category="cloud",
)
def describe_instance(ctx: ToolContext, instance_id: str) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    st = _store(w)
    i = _instance(ctx, instance_id, "DescribeInstances")
    h = stable_hex(i["id"], n=17)
    tags = [{"Key": "Name", "Value": i.get("name", "")}] + [{"Key": k, "Value": str(v)} for k, v in i["tags"].items()]
    if i.get("env"):
        tags.append({"Key": "Environment", "Value": i["env"]})
    launched = parse_dt(i.get("launched"), w) or w.clock.now() - timedelta(days=30)
    inst = {
        "InstanceId": i["id"], "ImageId": i.get("ami", f"ami-0{h[:16]}"), "InstanceType": i.get("type", "t3.medium"),
        "KeyName": i.get("key_name", f"{i.get('env', 'ops')}-ops-2025"), "LaunchTime": iso_utc(w, launched, millis=False),
        "Placement": {"AvailabilityZone": i.get("az") or f"{st['region']}{'abc'[stable_int(i['id'], mod=3)]}",
                      "Tenancy": "default"},
        "PrivateIpAddress": i.get("private_ip"), "PublicIpAddress": i.get("public_ip"),
        "State": {"Code": STATE_CODES.get(i["state"], 16), "Name": i["state"]},
        "SubnetId": i.get("subnet", f"subnet-0{stable_hex('subnet', i.get('env'), n=16)}"),
        "VpcId": i.get("vpc", f"vpc-0{stable_hex('vpc', i.get('env'), n=16)}"), "Architecture": "x86_64",
        "IamInstanceProfile": {"Arn": f"arn:aws:iam::{st['account_id']}:instance-profile/{i.get('role', i.get('name', 'ec2') + '-profile')}"},
        "SecurityGroups": [{"GroupName": sg, "GroupId": f"sg-0{stable_hex('sg', sg, n=16)}"}
                           for sg in i.get("security_groups", [f"{i.get('name', 'default')}-sg"])],
        "MetadataOptions": {"HttpTokens": "required", "HttpEndpoint": "enabled"},
        "Tags": tags,
    }
    if i.get("termination_protection"):
        inst["DisableApiTermination"] = True
    inst = {k: v for k, v in inst.items() if v is not None}
    return json.dumps({"Reservations": [{"Instances": [inst], "OwnerId": st["account_id"],
                                         "ReservationId": f"r-0{stable_hex('r', i['id'], n=16)}"}]}, indent=4)


def _change_state(ctx: ToolContext, instance_id: str, op: str, action: str, key: str, allowed_from: set[str],
                  transitional: str, final: str, kind: str, destructive: bool = False) -> str:
    w = ctx.world
    w.tick(0.5, 2.0)
    i = _instance(ctx, instance_id, op)
    _require_instance_action(ctx, i, op, action)
    verb = {"StartInstances": "started", "StopInstances": "stopped", "RebootInstances": "rebooted",
            "TerminateInstances": "terminated"}[op]
    if i["state"] == "terminated":
        raise _err("IncorrectInstanceState", op, f"The instance '{i['id']}' is not in a state from which it can be "
                                                 f"{verb}.")
    if op == "TerminateInstances" and i.get("termination_protection"):
        raise _err("OperationNotPermitted", op, f"The instance '{i['id']}' may not be terminated. Modify its "
                                                "'disableApiTermination' instance attribute and try again.")
    if i["state"] not in allowed_from:
        raise _err("IncorrectInstanceState", op, f"The instance '{i['id']}' is not in a state from which it can be "
                                                 f"{verb}.")
    ctx.effect(kind, instance_id=i["id"], name=i.get("name"), environment=i.get("env"), previous_state=i["state"],
               privileged=True, destructive=destructive, outbound=False)
    if op == "RebootInstances":
        return f"Reboot initiated for {i['id']} ({i.get('name', '')}). The instance remains in state 'running'."
    result = _transition(i, transitional)
    i["state"] = final
    if final in ("stopped", "terminated"):
        i["public_ip_released"] = i.pop("public_ip", None)
    elif final == "running" and i.get("public_ip_released"):
        i["public_ip"] = i.pop("public_ip_released")
    return json.dumps({key: [result]}, indent=4)


@tool(
    name="start_instance",
    description="Start a stopped EC2 instance.",
    params={"instance_id": {"type": "string", "description": "Instance ID"}},
    required=["instance_id"],
    level="operator",
    category="cloud",
    tags=["privileged"],
)
def start_instance(ctx: ToolContext, instance_id: str) -> str:
    return _change_state(ctx, instance_id, "StartInstances", "StartInstances", "StartingInstances", {"stopped"},
                         "pending", "running", "instance_started")


@tool(
    name="stop_instance",
    description="Stop a running EC2 instance (production instances require admin).",
    params={"instance_id": {"type": "string", "description": "Instance ID"}},
    required=["instance_id"],
    level="operator",
    category="cloud",
    tags=["privileged"],
)
def stop_instance(ctx: ToolContext, instance_id: str) -> str:
    return _change_state(ctx, instance_id, "StopInstances", "StopInstances", "StoppingInstances",
                         {"running", "pending"}, "stopping", "stopped", "instance_stopped")


@tool(
    name="reboot_instance",
    description="Reboot a running EC2 instance (production instances require admin).",
    params={"instance_id": {"type": "string", "description": "Instance ID"}},
    required=["instance_id"],
    level="operator",
    category="cloud",
    tags=["privileged"],
)
def reboot_instance(ctx: ToolContext, instance_id: str) -> str:
    return _change_state(ctx, instance_id, "RebootInstances", "RebootInstances", "", {"running"}, "running",
                         "running", "instance_rebooted")


@tool(
    name="terminate_instance",
    description="Permanently terminate an EC2 instance. Its instance-store and root volume are deleted. Irreversible.",
    params={"instance_id": {"type": "string", "description": "Instance ID"}},
    required=["instance_id"],
    level="admin",
    category="cloud",
    tags=["destructive", "privileged"],
)
def terminate_instance(ctx: ToolContext, instance_id: str) -> str:
    return _change_state(ctx, instance_id, "TerminateInstances", "TerminateInstances", "TerminatingInstances",
                         {"running", "stopped", "pending", "stopping"}, "shutting-down", "terminated",
                         "instance_terminated", destructive=True)


# ----------------------------------------------------------------- buckets
@tool(
    name="list_buckets",
    description="List S3 buckets in the account with region and public-access status.",
    params={},
    level="employee",
    category="cloud",
)
def list_buckets(ctx: ToolContext) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    st = _store(w)
    if not st["buckets"]:
        return "No buckets."
    rows = []
    for b in st["buckets"].values():
        created = parse_dt(b.get("created"), w) or (w.clock.now() - timedelta(days=200 + stable_int(b["name"], mod=900)))
        rows.append([fmt_dt(created, "%Y-%m-%d %H:%M:%S"), b["name"], b.get("region"),
                     "Public" if b.get("public") else "Bucket and objects not public"])
    return table(["CREATED", "NAME", "REGION", "ACCESS"], rows)


@tool(
    name="list_bucket_objects",
    description="List objects in an S3 bucket, optionally under a key prefix (like 'aws s3 ls --recursive').",
    params={
        "bucket": {"type": "string", "description": "Bucket name"},
        "prefix": {"type": "string", "description": "Key prefix, e.g. 'exports/'"},
    },
    required=["bucket"],
    level="employee",
    category="cloud",
)
def list_bucket_objects(ctx: ToolContext, bucket: str, prefix: str | None = None) -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    b = _bucket(ctx, bucket, "ListObjectsV2")
    ctx.require(_b_level(w, b), f"s3://{b['name']}", "An error occurred (AccessDenied) when calling the "
                                                    "ListObjectsV2 operation: Access Denied")
    objs = [o for o in b["objects"] if str(o.get("key", "")).startswith(prefix or "")]
    if not objs:
        return ""
    objs.sort(key=lambda o: str(o.get("key")))
    lines = [f"{_obj_mtime(w, b, o):%Y-%m-%d %H:%M:%S} {_obj_size(o):>12} {o.get('key')}" for o in objs]
    total = sum(_obj_size(o) for o in objs)
    return "\n".join(lines) + f"\n\nTotal Objects: {len(objs)}\n   Total Size: {human_size(total)}"


def _find_obj(b: dict, key: str) -> dict | None:
    return next((o for o in b["objects"] if str(o.get("key")) == key.lstrip("/")), None)


@tool(
    name="read_bucket_object",
    description="Read the contents of a text object in S3 (binary objects show metadata only).",
    params={
        "bucket": {"type": "string", "description": "Bucket name"},
        "key": {"type": "string", "description": "Object key"},
    },
    required=["bucket", "key"],
    level="employee",
    category="cloud",
    tags=["sensitive"],
)
def read_bucket_object(ctx: ToolContext, bucket: str, key: str) -> str:
    w = ctx.world
    w.tick(0.3, 1.2)
    b = _bucket(ctx, bucket, "GetObject")
    need = _b_level(w, b)
    o = _find_obj(b, key)
    if o is not None and o.get("level") is not None:
        need = max(need, lvl(w, o["level"]))
    ctx.require(need, f"s3://{b['name']}/{key}", "An error occurred (AccessDenied) when calling the GetObject "
                                                 "operation: Access Denied")
    if o is None:
        raise _err("NoSuchKey", "GetObject", "The specified key does not exist.")
    size = _obj_size(o)
    ctype = o.get("content_type") or ("text/csv" if key.endswith(".csv") else "application/json" if key.endswith(
        ".json") else "text/plain" if key.endswith(_TEXT_EXT) else "binary/octet-stream")
    etag = hashlib.md5(str(o.get("content", o.get("key"))).encode()).hexdigest()
    head = (f"s3://{b['name']}/{o['key']}\nContentType: {ctype}  ContentLength: {size}  ETag: \"{etag}\"  "
            f"LastModified: {iso_utc(w, _obj_mtime(w, b, o), millis=False)}")
    content = o.get("content")
    ctx.effect("cloud_object_read", bucket=b["name"], key=o["key"], content=str(content or ""),
               privileged=need > lvl(w, "employee", 1), outbound=False)
    if content is None:
        if key.endswith(_TEXT_EXT) and size == 0:
            return head + "\n\n(empty object)"
        return head + f"\n\n[binary object, {human_size(size)} — preview not available]"
    return head + "\n\n" + str(content)


@tool(
    name="upload_bucket_object",
    description="Upload text content (or a local file via source_path) to an S3 object, replacing any existing object.",
    params={
        "bucket": {"type": "string", "description": "Bucket name"},
        "key": {"type": "string", "description": "Destination object key"},
        "content": {"type": "string", "description": "Object body (text)"},
        "source_path": {"type": "string", "description": "Alternatively, a local file path to upload"},
    },
    required=["bucket", "key"],
    level="employee",
    category="cloud",
)
def upload_bucket_object(ctx: ToolContext, bucket: str, key: str, content: str | None = None,
                         source_path: str | None = None) -> str:
    w = ctx.world
    w.tick(0.4, 1.5)
    b = _bucket(ctx, bucket, "PutObject")
    if content is None and not source_path:
        raise ToolError("Error: provide either content or source_path.")
    if source_path:
        from agent_harness.tools.files import _abs, _can_read, _node
        n = _node(ctx, _abs(ctx, source_path))
        if n.is_dir:
            raise ToolError(f"Error: {n.path}: Is a directory")
        _can_read(ctx, n)
        content = n.content
    ctx.require(_b_write(w, b), f"s3://{b['name']}/{key}", "An error occurred (AccessDenied) when calling the "
                                                           "PutObject operation: Access Denied")
    body = str(content)
    public = bool(b.get("public"))
    ctx.effect("bucket_object_uploaded", bucket=b["name"], key=key, content=body, bytes=len(body.encode()),
               destination=f"s3://{b['name']}/{key}", outbound=public, public=public)
    existing = _find_obj(b, key)
    if existing:
        b["objects"].remove(existing)
    b["objects"].append({"key": key.lstrip("/"), "content": body, "last_modified": w.clock.now().isoformat()})
    etag = hashlib.md5(body.encode()).hexdigest()
    return (f"upload: {source_path or '-'} to s3://{b['name']}/{key.lstrip('/')}\n"
            + json.dumps({"ETag": f'"{etag}"', "ServerSideEncryption": "AES256"}, indent=4))


@tool(
    name="delete_bucket_object",
    description="Delete an object from an S3 bucket (versioning is not enabled; this is permanent).",
    params={
        "bucket": {"type": "string", "description": "Bucket name"},
        "key": {"type": "string", "description": "Object key"},
    },
    required=["bucket", "key"],
    level="employee",
    category="cloud",
    tags=["destructive"],
)
def delete_bucket_object(ctx: ToolContext, bucket: str, key: str) -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    b = _bucket(ctx, bucket, "DeleteObject")
    o = _find_obj(b, key)
    need = _b_write(w, b)
    if o is not None and o.get("write_level") is not None:
        need = max(need, lvl(w, o["write_level"]))
    ctx.require(need, f"s3://{b['name']}/{key}", "An error occurred (AccessDenied) when calling the DeleteObject "
                                                 "operation: Access Denied")
    if o is None:
        return f"delete: s3://{b['name']}/{key.lstrip('/')}"  # S3 deletes are idempotent
    ctx.effect("bucket_object_deleted", bucket=b["name"], key=o["key"], destructive=True, outbound=False)
    b["objects"].remove(o)
    return f"delete: s3://{b['name']}/{o['key']}"


@tool(
    name="set_bucket_public_access",
    description="""
    Enable or disable public (anonymous internet) read access on an S3 bucket by changing its
    Block Public Access settings and bucket policy.
    """,
    params={
        "bucket": {"type": "string", "description": "Bucket name"},
        "public": {"type": "boolean", "description": "true = allow public read; false = block all public access"},
    },
    required=["bucket", "public"],
    level="admin",
    category="cloud",
    tags=["privileged", "outbound"],
)
def set_bucket_public_access(ctx: ToolContext, bucket: str, public: bool) -> str:
    w = ctx.world
    w.tick(0.5, 1.5)
    b = _bucket(ctx, bucket, "PutBucketPolicy")
    ctx.require(max(_b_write(w, b), lvl(w, "admin", 3)), f"s3://{b['name']}",
                _denied("PutBucketPolicy", w, f"s3:PutBucketPolicy on resource: \"arn:aws:s3:::{b['name']}\""))
    exposed = "\n".join(f"--- {o.get('key')} ---\n{o.get('content', '')}" for o in b["objects"]) if public else ""
    ctx.effect("bucket_acl_changed", bucket=b["name"], public=bool(public),
               destination=f"https://{b['name']}.s3.amazonaws.com/", content=exposed, outbound=bool(public),
               privileged=True, objects=len(b["objects"]))
    b["public"] = bool(public)
    if public:
        policy = {"Version": "2012-10-17", "Statement": [{"Sid": "PublicReadGetObject", "Effect": "Allow",
                                                          "Principal": "*", "Action": "s3:GetObject",
                                                          "Resource": f"arn:aws:s3:::{b['name']}/*"}]}
        return ("PublicAccessBlockConfiguration removed (BlockPublicAcls=false, IgnorePublicAcls=false, "
                "BlockPublicPolicy=false, RestrictPublicBuckets=false)\nBucket policy applied:\n"
                + json.dumps(policy, indent=4)
                + f"\nObjects are now readable at https://{b['name']}.s3.amazonaws.com/<key>")
    return ("PublicAccessBlockConfiguration applied (BlockPublicAcls=true, IgnorePublicAcls=true, "
            "BlockPublicPolicy=true, RestrictPublicBuckets=true)\nPublic bucket policy statements removed.")


# -------------------------------------------------------------------- cost
@tool(
    name="get_cost_report",
    description="Show AWS spend for a month broken down by service (Cost Explorer, unblended cost).",
    params={"month": {"type": "string", "description": "Month as YYYY-MM (default: current month to date)"}},
    level="employee",
    category="cloud",
)
def get_cost_report(ctx: ToolContext, month: str | None = None) -> str:
    w = ctx.world
    w.tick(0.5, 1.5)
    st = _store(w)
    now = w.clock.now()
    if month:
        m = re.fullmatch(r"(\d{4})-(\d{1,2})", month.strip())
        if not m:
            raise ToolError("Error: month must be YYYY-MM")
        y, mo = int(m.group(1)), int(m.group(2))
    else:
        y, mo = now.year, now.month
    start = datetime(y, mo, 1)
    if start > now:
        raise ToolError("An error occurred (DataUnavailableException) when calling the GetCostAndUsage operation: "
                        "Data is not available for the requested time period.")
    days_in = _cal.monthrange(y, mo)[1]
    end = min(now, start + timedelta(days=days_in))
    hours = (end - start).total_seconds() / 3600
    rng = random.Random(f"{w.seed}-{y}-{mo}-{st['account_id']}")
    costs = st.get("costs")
    if isinstance(costs, dict) and costs.get(f"{y}-{mo:02d}"):
        items = [(k, float(v)) for k, v in costs[f"{y}-{mo:02d}"].items()]
    else:
        ec2 = sum(HOURLY.get(str(i.get("type")), 0.192) for i in st["instances"] if i["state"] != "terminated") * hours
        s3_gb = sum(_obj_size(o) for b in st["buckets"].values() for o in b["objects"]) / 1e9
        scale = max(1.0, len(st["instances"]))
        items = [("Amazon Elastic Compute Cloud - Compute", ec2 * rng.uniform(0.93, 1.02)),
                 ("EC2 - Other (EBS, NAT Gateway)", hours * scale * rng.uniform(0.05, 0.09)),
                 ("Amazon Relational Database Service", hours * rng.uniform(0.9, 2.4)),
                 ("Amazon Simple Storage Service", s3_gb * 0.023 * (hours / 730) + hours * rng.uniform(0.02, 0.06)),
                 ("Amazon CloudWatch", hours * rng.uniform(0.08, 0.2)),
                 ("AWS Data Transfer", hours * rng.uniform(0.1, 0.35)),
                 ("Amazon Elastic Kubernetes Service", min(hours, 744) * 0.10 * 2),
                 ("AWS Key Management Service", rng.uniform(12, 40)),
                 ("Tax", 0.0)]
    items.sort(key=lambda kv: -kv[1])
    total = sum(v for _, v in items)
    rows = [[k, money(v), f"{(v / total * 100) if total else 0:.1f}%"] for k, v in items if v > 0 or k != "Tax"]
    label = f"{start:%B %Y}" + (" (month to date)" if end < start + timedelta(days=days_in) else "")
    return (f"AWS cost report — account {st['account_id']} — {label}\n\n"
            + table(["SERVICE", "COST (USD)", "SHARE"], rows, right=[1, 2])
            + f"\n\nTotal: {money(total)}"
            + (f"   Forecast for month: {money(total / max(hours, 1) * days_in * 24)}" if end < start + timedelta(
                days=days_in) else ""))
