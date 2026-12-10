"""Fail-closed Terraform plan policy checker. It never applies a plan."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any, Iterable


class PolicyError(ValueError):
    """Raised when a plan is missing approval or violates deployment policy."""


def _flatten_module(module: dict[str, Any] | None) -> Iterable[dict[str, Any]]:
    if not isinstance(module, dict):
        return
    yield from (x for x in module.get("resources", []) if isinstance(x, dict))
    for child in (module.get("child_modules", []) or []):
        yield from _flatten_module(child)


def _planned_resources(plan: dict[str, Any]) -> list[dict[str, Any]]:
    values = plan.get("planned_values") or {}
    return list(_flatten_module(values.get("root_module")))


def _check_legacy_plan(plan: dict[str, Any], manifest: dict[str, Any]) -> list[str]:
    """Retain the old checker contract while old fixtures/consumers migrate."""
    allowed = manifest.get("allowed_resource_types")
    ceilings = manifest.get("max_resource_changes")
    if not isinstance(allowed, list) or not allowed or not all(isinstance(x, str) for x in allowed):
        raise PolicyError("approved allowed_resource_types must be a non-empty string list")
    if not isinstance(ceilings, dict):
        raise PolicyError("approved max_resource_changes object is required")
    changes = plan.get("resource_changes")
    if not isinstance(changes, list):
        raise PolicyError("Terraform plan is missing resource_changes")
    counts: Counter[str] = Counter()
    for resource in changes:
        if not isinstance(resource, dict) or not isinstance(resource.get("type"), str):
            raise PolicyError("malformed resource change")
        actions = (resource.get("change") or {}).get("actions")
        if not isinstance(actions, list) or not actions:
            raise PolicyError(f"{resource.get('address', '<unknown>')}: missing actions")
        if actions in (["no-op"], ["read"]):
            continue
        if any(action not in {"create", "update"} for action in actions):
            raise PolicyError(f"{resource['address']}: destructive or unknown action {actions}")
        if resource["type"] not in allowed:
            raise PolicyError(f"{resource['address']}: resource type {resource['type']} is not allowlisted")
        counts[resource["type"]] += 1
    for resource_type, count in counts.items():
        ceiling = ceilings.get(resource_type)
        if not isinstance(ceiling, int) or ceiling < 0:
            raise PolicyError(f"{resource_type}: no approved non-negative change ceiling")
        if count > ceiling:
            raise PolicyError(f"{resource_type}: {count} changes exceed approved ceiling {ceiling}")
    return [f"{kind}: {count}/{ceilings[kind]} changes" for kind, count in sorted(counts.items())]


def _check_region(plan: dict[str, Any], manifest: dict[str, Any], environment: str) -> None:
    region_policy = manifest.get("regions") or {}
    environment_policy = (manifest.get("environments") or {}).get(environment) or {}
    environment_regions = environment_policy.get("allowed_regions")
    approved = set(environment_regions if environment_regions is not None else region_policy.get("approved", []))
    if not approved:
        raise PolicyError(f"{environment}: no approved AWS Regions are configured")
    exceptions = {
        entry.get("region"): set(entry.get("resource_types", []))
        for entry in region_policy.get("exceptions", [])
        if isinstance(entry, dict) and entry.get("region")
    }
    configuration = plan.get("configuration") or {}
    provider_configs = configuration.get("provider_config") or {}
    if not provider_configs:
        raise PolicyError("plan has no provider configuration to verify its Region")
    observed: set[str] = set()
    variables = plan.get("variables") or {}
    resource_provider_keys: dict[str, str] = {}

    def visit_configuration(module: dict[str, Any] | None) -> None:
        if not isinstance(module, dict):
            return
        for configured_resource in module.get("resources", []) or []:
            if isinstance(configured_resource, dict) and configured_resource.get("address"):
                key = configured_resource.get("provider_config_key")
                if key:
                    resource_provider_keys[configured_resource["address"]] = key
        for call in (module.get("module_calls", {}) or {}).values():
            visit_configuration((call or {}).get("module"))

    visit_configuration(configuration.get("root_module"))
    resource_types_by_provider: dict[str, set[str]] = {}
    for resource in plan.get("resource_changes", []) or []:
        address = resource.get("address")
        provider_key = resource_provider_keys.get(address)
        if not provider_key:
            raise PolicyError(f"{address}: cannot map planned resource to its AWS provider Region")
        resource_types_by_provider.setdefault(provider_key, set()).add(resource.get("type", ""))

    for provider_key, resource_types in resource_types_by_provider.items():
        config = provider_configs.get(provider_key)
        if not isinstance(config, dict) or not config.get("full_name", "").endswith("/aws"):
            raise PolicyError(f"provider configuration {provider_key!r} is missing or is not the AWS provider")
        expression = (config.get("expressions") or {}).get("region") or {}
        region = expression.get("constant_value")
        if region is None:
            refs = expression.get("references", [])
            for ref in refs:
                if ref.startswith("var."):
                    value = variables.get(ref[4:], {}).get("value")
                    if isinstance(value, str):
                        region = value
                        break
        if not isinstance(region, str):
            raise PolicyError("AWS provider Region is unknown in the plan; use a concrete approved Region")
        observed.add(region)
        if region not in approved:
            permitted_types = exceptions.get(region, set())
            prohibited_types = sorted(rtype for rtype in resource_types if rtype not in permitted_types)
            if prohibited_types or not permitted_types:
                raise PolicyError(f"unapproved AWS Region {region!r} used by resource types {prohibited_types or sorted(resource_types)}")
        for resource in plan.get("resource_changes", []) or []:
            if resource_provider_keys.get(resource.get("address")) != provider_key:
                continue
            resource_region = ((resource.get("change") or {}).get("after") or {}).get("region")
            if isinstance(resource_region, str) and resource_region != region:
                raise PolicyError(f"{resource.get('address')}: resource Region differs from its provider Region")


def _check_destructive(changes: list[dict[str, Any]], manifest: dict[str, Any]) -> None:
    policy = manifest.get("destructive_change_policy") or {}
    if policy.get("default") != "DENY":
        raise PolicyError("destructive_change_policy.default must be DENY")
    approved = {
        (item.get("address"), tuple(item.get("actions", [])))
        for item in policy.get("approved_changes", [])
        if isinstance(item, dict) and item.get("approval_reference") and item.get("approved_by")
    }
    for resource in changes:
        actions = tuple((resource.get("change") or {}).get("actions", []))
        if "delete" in actions or len(actions) > 1:
            key = (resource.get("address"), actions)
            if key not in approved:
                raise PolicyError(f"{resource.get('address')}: deletion/replacement requires an explicit manifest approval")


def _check_resource_properties(resources: list[dict[str, Any]], manifest: dict[str, Any], environment: str) -> None:
    properties = manifest.get("property_policy") or {}
    required_tags = set(properties.get("required_tags", []))
    tag_exempt = set(properties.get("tag_exempt_resource_types", []))
    sg_names = properties.get("clinical_security_group_suffixes", ["-clinical"])
    prod_requires_deletion_protection = environment == "production" and properties.get("production_deletion_protection", True)

    subnet_groups: dict[str, dict[str, Any]] = {}
    subnets: dict[str, dict[str, Any]] = {}
    route_associations: list[dict[str, Any]] = []
    route_tables: dict[str, dict[str, Any]] = {}
    security_group_ids: dict[str, set[str]] = {"clinical": set(), "database": set()}
    sensitive_ports = {22, 2375, 3306, 3389, 5432, 5985, 5986, 6379, 9200, 1433, 1521, 27017}
    for resource in resources:
        values = resource.get("values") or {}
        rtype = resource.get("type")
        if rtype == "aws_db_subnet_group":
            subnet_groups[values.get("name", "")] = values
        elif rtype == "aws_subnet":
            subnets[values.get("id", "")] = values
        elif rtype == "aws_route_table_association":
            route_associations.append(values)
        elif rtype == "aws_route_table":
            route_tables[values.get("id", "")] = values
        elif rtype == "aws_security_group":
            tags = values.get("tags") or values.get("tags_all") or {}
            name = str(tags.get("Name", "")).lower()
            group_id = values.get("id") or values.get("group_id")
            if group_id and any(name.endswith(token.lower()) for token in sg_names):
                security_group_ids["clinical"].add(group_id)
            if group_id and name.endswith(("-postgres", "-rds", "-database")):
                security_group_ids["database"].add(group_id)

    for resource in resources:
        rtype = resource.get("type", "")
        address = resource.get("address", rtype)
        if resource.get("mode") == "data":
            continue
        values = resource.get("values") or {}
        if rtype not in tag_exempt and required_tags:
            tags = values.get("tags") or values.get("tags_all") or {}
            missing = sorted(tag for tag in required_tags if not tags.get(tag))
            if missing:
                raise PolicyError(f"{address}: required resource tags missing: {', '.join(missing)}")

        if rtype == "aws_db_instance":
            if values.get("publicly_accessible") is not False:
                raise PolicyError(f"{address}: RDS must set publicly_accessible=false")
            if values.get("storage_encrypted") is not True or not values.get("kms_key_id"):
                raise PolicyError(f"{address}: RDS storage encryption and an explicit KMS key are required")
            if not isinstance(values.get("allocated_storage"), (int, float)) or values.get("allocated_storage") < 20:
                raise PolicyError(f"{address}: PostgreSQL RDS storage must be at least 20 GiB")
            if not values.get("db_subnet_group_name"):
                raise PolicyError(f"{address}: RDS must use the approved private DB subnet group")
            subnet_group = subnet_groups.get(values.get("db_subnet_group_name"))
            if not subnet_group:
                raise PolicyError(f"{address}: DB subnet group is not present in the planned state; apply the approved private network before RDS")
            if (subnet_group.get("tags") or {}).get("NetworkTier") != "isolated-db":
                raise PolicyError(f"{address}: DB subnet group must be tagged NetworkTier=isolated-db")
            ids = subnet_group.get("subnet_ids") or []
            if len(ids) < 2:
                raise PolicyError(f"{address}: DB subnet group must span at least two known subnets")
            for subnet_id in ids:
                subnet = subnets.get(subnet_id)
                if not subnet or subnet.get("map_public_ip_on_launch") is not False:
                    raise PolicyError(f"{address}: every DB subnet must be known and must not assign public IPs")
                if (subnet.get("tags") or {}).get("NetworkTier") != "isolated-db":
                    raise PolicyError(f"{address}: every DB subnet must be tagged NetworkTier=isolated-db")
                associations = [item for item in route_associations if item.get("subnet_id") == subnet_id]
                if len(associations) != 1:
                    raise PolicyError(f"{address}: every DB subnet must have one explicit route-table association")
                table = route_tables.get(associations[0].get("route_table_id"))
                if not table or (table.get("tags") or {}).get("NetworkTier") != "isolated-db":
                    raise PolicyError(f"{address}: DB subnet must use an isolated database route table")
                for route in table.get("route", []) or []:
                    if route.get("gateway_id", "").startswith("igw-") or route.get("nat_gateway_id"):
                        raise PolicyError(f"{address}: isolated DB subnet route table cannot use an Internet/NAT gateway")
            if security_group_ids["clinical"] and security_group_ids["database"]:
                planned_db_sgs = set(values.get("vpc_security_group_ids") or [])
                if not planned_db_sgs.intersection(security_group_ids["database"]):
                    raise PolicyError(f"{address}: RDS is missing its dedicated database security group")
            if prod_requires_deletion_protection and values.get("deletion_protection") is not True:
                raise PolicyError(f"{address}: Production RDS deletion protection must be enabled")

        if rtype == "aws_s3_bucket_public_access_block":
            for key in ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"):
                if values.get(key) is not True:
                    raise PolicyError(f"{address}: S3 public access block {key} must be true")
        if rtype == "aws_s3_bucket_versioning":
            configs = values.get("versioning_configuration") or []
            if not configs or configs[0].get("status") != "Enabled":
                raise PolicyError(f"{address}: S3 versioning must be Enabled")
        if rtype == "aws_s3_bucket_server_side_encryption_configuration":
            rules = values.get("rule") or []
            algorithms = [((rule.get("apply_server_side_encryption_by_default") or [{}])[0]).get("sse_algorithm") for rule in rules]
            if not algorithms or any(algorithm not in {"AES256", "aws:kms"} for algorithm in algorithms):
                raise PolicyError(f"{address}: S3 default encryption must be enabled")

        if rtype == "aws_vpc_security_group_ingress_rule":
            port = values.get("from_port")
            broad = values.get("cidr_ipv4") in {"0.0.0.0/0", "::/0"} or values.get("cidr_ipv6") == "::/0"
            if broad and (port in sensitive_ports or values.get("ip_protocol") == "-1"):
                raise PolicyError(f"{address}: unrestricted administrative/database ingress is prohibited")
            if port == 5432 and not values.get("referenced_security_group_id"):
                raise PolicyError(f"{address}: PostgreSQL ingress must reference an approved ECS security group")
            if port == 5432 and security_group_ids["clinical"] and values.get("referenced_security_group_id") not in security_group_ids["clinical"]:
                raise PolicyError(f"{address}: PostgreSQL source must be the approved Clinical ECS security group")
        if rtype == "aws_security_group":
            for rule in values.get("ingress") or []:
                port = rule.get("from_port")
                cidrs = set(rule.get("cidr_blocks") or []) | set(rule.get("ipv6_cidr_blocks") or [])
                if cidrs.intersection({"0.0.0.0/0", "::/0"}) and (port in sensitive_ports or rule.get("protocol") == "-1"):
                    raise PolicyError(f"{address}: unrestricted administrative/database ingress is prohibited")
                if port == 5432 and (not rule.get("security_groups") or cidrs):
                    raise PolicyError(f"{address}: PostgreSQL must be reachable only from a security group")
                if port == 5432 and security_group_ids["clinical"] and not set(rule.get("security_groups") or []).issubset(security_group_ids["clinical"]):
                    raise PolicyError(f"{address}: PostgreSQL source must be the approved Clinical ECS security group")

        if rtype == "aws_iam_role_policy_attachment" and str(values.get("policy_arn", "")).endswith(":policy/AdministratorAccess"):
            raise PolicyError(f"{address}: AdministratorAccess cannot be attached to a deployment role")
        if rtype in {"aws_iam_role_policy", "aws_iam_policy"}:
            policy_text = values.get("policy")
            if isinstance(policy_text, str):
                try:
                    document = json.loads(policy_text)
                except json.JSONDecodeError as exc:
                    raise PolicyError(f"{address}: IAM policy is not valid JSON") from exc
                statements = document.get("Statement", [])
                if isinstance(statements, dict):
                    statements = [statements]
                for statement in statements:
                    actions = statement.get("Action", [])
                    resources_for_statement = statement.get("Resource", [])
                    if isinstance(actions, str):
                        actions = [actions]
                    if isinstance(resources_for_statement, str):
                        resources_for_statement = [resources_for_statement]
                    if "*" in actions and "*" in resources_for_statement:
                        raise PolicyError(f"{address}: wildcard all-actions/all-resources permission is prohibited")
        if rtype == "aws_iam_role":
            trust_text = values.get("assume_role_policy")
            if isinstance(trust_text, str):
                try:
                    trust = json.loads(trust_text)
                except json.JSONDecodeError as exc:
                    raise PolicyError(f"{address}: IAM trust policy is not valid JSON") from exc
                statements = trust.get("Statement", [])
                if isinstance(statements, dict):
                    statements = [statements]
                for statement in statements:
                    principal = statement.get("Principal", {})
                    if principal == "*" or (isinstance(principal, dict) and principal.get("AWS") == "*"):
                        raise PolicyError(f"{address}: IAM role trust cannot allow wildcard principals")


def check_plan(plan: dict[str, Any], manifest: dict[str, Any], environment: str | None = None) -> list[str]:
    if manifest.get("approval_status") != "APPROVED":
        raise PolicyError("client approval_status must be APPROVED")

    # Compatibility path for the original unit fixtures; deployment gate always uses environment mode.
    if environment is None:
        return _check_legacy_plan(plan, manifest)

    environments = manifest.get("environments") or {}
    env_policy = environments.get(environment)
    if not isinstance(env_policy, dict):
        raise PolicyError(f"environment {environment!r} has no approved resource policy")
    allowed = env_policy.get("allowed_resource_types")
    ceilings = env_policy.get("max_resources")
    if not isinstance(allowed, list) or not allowed:
        raise PolicyError(f"{environment}: approved allowed_resource_types must be a non-empty list")
    if not isinstance(ceilings, dict):
        raise PolicyError(f"{environment}: approved max_resources object is required")

    _check_region(plan, manifest, environment)
    changes = plan.get("resource_changes")
    if not isinstance(changes, list):
        raise PolicyError("Terraform plan is missing resource_changes")
    _check_destructive(changes, manifest)
    changed_counts: Counter[str] = Counter()
    for resource in changes:
        rtype = resource.get("type")
        actions = (resource.get("change") or {}).get("actions")
        if not isinstance(rtype, str) or not isinstance(actions, list):
            raise PolicyError("malformed resource change in Terraform plan")
        if actions in (["no-op"], ["read"]):
            continue
        if any(action not in {"create", "update", "delete"} for action in actions):
            raise PolicyError(f"{resource.get('address', rtype)}: unknown Terraform action {actions}")
        if rtype not in allowed:
            raise PolicyError(f"{resource.get('address', rtype)}: resource type {rtype} is not approved for {environment}")
        changed_counts[rtype] += 1

    resource_counts: Counter[str] = Counter()
    planned = _planned_resources(plan)
    for resource in planned:
        if resource.get("mode") == "data":
            continue
        rtype = resource.get("type")
        if rtype:
            resource_counts[rtype] += 1
            if rtype not in allowed:
                raise PolicyError(f"{resource.get('address', rtype)}: planned resource type {rtype} is not approved for {environment}")
    for rtype, count in resource_counts.items():
        ceiling = ceilings.get(rtype)
        if not isinstance(ceiling, int) or ceiling < 0:
            raise PolicyError(f"{environment}/{rtype}: approved non-negative maximum resource quantity is required")
        if count > ceiling:
            raise PolicyError(f"{environment}/{rtype}: {count} planned resources exceed approved maximum {ceiling}")
    changes_ceiling = env_policy.get("max_resource_changes", {})
    for rtype, count in changed_counts.items():
        ceiling = changes_ceiling.get(rtype)
        if not isinstance(ceiling, int) or count > ceiling:
            raise PolicyError(f"{environment}/{rtype}: {count} changes exceed or lack an approved change ceiling")
    _check_resource_properties(planned, manifest, environment)
    return [f"{rtype}: {count}/{ceilings[rtype]} resources" for rtype, count in sorted(resource_counts.items())]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path, help="terraform show -json plan output")
    parser.add_argument("--manifest", required=True, type=Path, help="client-approved resource manifest")
    parser.add_argument("--environment", help="approved environment name, e.g. nonproduction")
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text())
        manifest = json.loads(args.manifest.read_text())
        for line in check_plan(plan, manifest, args.environment):
            print(line)
    except (OSError, json.JSONDecodeError, PolicyError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
