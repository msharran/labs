"""Terraform external data program for read-only EC2 selection metadata."""

import json
import re
import subprocess
import sys


AMI_ID = re.compile(r"ami-(?:[0-9a-f]{8}|[0-9a-f]{17})")
BOOT_MODES = {"legacy-bios", "uefi"}


def exact_records(records, field, requested):
    result = {}
    for record in records:
        key = record[field]
        if key not in requested or key in result:
            raise ValueError(f"Unexpected or duplicate {field}: {key}")
        result[key] = record
    return result


def type_metadata_issue(metadata, arch):
    if metadata is None:
        return "instance type metadata not returned"
    modes = set(metadata.get("SupportedBootModes") or [])
    if not modes or not modes <= BOOT_MODES:
        return "missing or unsupported boot mode metadata"
    if arch not in ((metadata.get("ProcessorInfo") or {}).get("SupportedArchitectures") or []):
        return f"metadata lacks {arch} support"
    if "on-demand" not in (metadata.get("SupportedUsageClasses") or []):
        return "metadata lacks on-demand support"
    return None


def lookup(query):
    def aws(service, action, *arguments):
        command = ["aws", "--profile", query["profile"], "--region", query["region"],
                   "--no-cli-pager", "--no-cli-auto-prompt", "--output", "json",
                   service, action, *arguments]
        process = subprocess.run(command, capture_output=True, text=True, check=False)
        if process.returncode:
            raise ValueError(f"{service} {action} failed: {process.stderr.strip()}")
        return json.loads(process.stdout)

    requests = json.loads(query["requests"])
    ids = sorted({request["custom_ami"] for request in requests.values() if request["custom_ami"] is not None})
    if not all(AMI_ID.fullmatch(image_id) for image_id in ids):
        raise ValueError("Invalid custom AMI ID")
    try:
        version = subprocess.run(["aws", "--version"], capture_output=True, text=True, check=False)
    except FileNotFoundError as error:
        raise ValueError("AWS CLI v2 is required; aws was not found on PATH") from error
    if version.returncode or not re.search(r"\baws-cli/2\.", version.stdout + version.stderr):
        raise ValueError("AWS CLI v2 is required for EC2 selection")
    if aws("sts", "get-caller-identity")["Account"] != query["account_id"]:
        raise ValueError("AWS CLI account does not match the Terraform workload account")

    candidates = sorted({candidate for request in requests.values() for candidate in request["candidates"]})
    # Request metadata for regional misses too; the AZ offering lookup decides placement.
    types = exact_records(aws("ec2", "describe-instance-types", "--include-unsupported-in-region", "--filters",
                              json.dumps([{"Name": "instance-type", "Values": candidates}]))["InstanceTypes"],
                          "InstanceType", candidates)

    images = {}
    if ids:
        images = exact_records(aws("ec2", "describe-images", "--include-deprecated", "--filters",
                                   json.dumps([{"Name": "image-id", "Values": ids}]))["Images"], "ImageId", ids)

    boot_modes = {}
    type_issues = {}
    custom_images = {}
    for key, request in requests.items():
        arch = request["arch"]
        type_issues[key] = {}
        for candidate in request["candidates"]:
            issue = type_metadata_issue(types.get(candidate), arch)
            if issue is None:
                boot_modes[candidate] = sorted(set(types[candidate]["SupportedBootModes"]))
            else:
                type_issues[key][candidate] = issue
        image = images.get(request["custom_ami"])
        if image is None:
            continue
        mode = image.get("BootMode", "")
        required_modes = (BOOT_MODES if mode == "uefi-preferred" else
                          {mode or ("uefi" if arch == "arm64" else "legacy-bios")})
        if arch == "arm64":
            required_modes &= {"uefi"}
        # Missing or unusable type metadata does not establish a custom AMI mismatch.
        tier_boot_mismatch = not type_issues[key] and not any(
            required_modes.intersection(boot_modes[candidate]) for candidate in request["candidates"]
        )
        if (image["Architecture"] != arch or image["RootDeviceType"] != "ebs" or
                image["VirtualizationType"] != "hvm" or image.get("EnaSupport") is not True or
                not required_modes.intersection(BOOT_MODES) or tier_boot_mismatch):
            raise ValueError(f"{key}: incompatible custom AMI {image['ImageId']}; require {arch}, EBS, HVM, ENA and a compatible tier boot mode")
        if image["State"] == "available":
            custom_images[key] = {"ami_id": image["ImageId"], "boot_mode": mode}
        elif image["State"] not in {"pending", "deregistered", "transient", "failed", "error", "invalid", "disabled"}:
            raise ValueError(f"{key}: unexpected AMI state for {image['ImageId']}: {image['State']}")

    return {"boot_modes": boot_modes, "type_issues": type_issues, "custom_images": custom_images}


if __name__ == "__main__":
    try:
        print(json.dumps({"catalog": json.dumps(lookup(json.load(sys.stdin)))}))
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"EC2 selection lookup: {error}")
