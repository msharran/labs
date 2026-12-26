# /// script
# requires-python = ">=3.11"
# dependencies = ["boto3==1.45.8", "botocore==1.45.8"]
# ///
"""Prepare the shared Floci state bucket and regional network fixtures.

Run from the project root: uv run tests/floci/bootstrap.py
"""

import argparse
import configparser
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

ENDPOINT = "http://127.0.0.1:14566"
ACCOUNT = "000000000000"
BUCKET = "curated-ec2-local-state"
WORK = Path(__file__).resolve().parents[2] / ".work" / "floci"
OVERLAYS = {
    "dev-east": ("us-east-1", "x86_64", "t3.small", "10.124"),
    "stage-west": ("us-west-2", "arm64", "t4g.small", "10.125"),
}


def require_loopback(request, **_):
    url = urlsplit(request.url)
    if (url.scheme, url.netloc) != ("http", "127.0.0.1:14566"):
        raise RuntimeError("Refusing an AWS API request outside the Floci loopback endpoint")


def client(service, scope):
    region = "us-east-1" if scope == "state" else OVERLAYS[scope][0]
    # Ignore shared profile overrides, environment proxies, and discovered endpoints.
    api = boto3.client(
        service,
        region_name=region,
        endpoint_url=ENDPOINT,
        aws_access_key_id="test",
        aws_secret_access_key="test",
        aws_session_token=None,
        config=Config(
            proxies={}, endpoint_discovery_enabled=False,
            connect_timeout=3, read_timeout=60,
            s3={"addressing_style": "path"},
        ),
    )
    api.meta.events.register("before-send.*.*", require_loopback)
    return api


def check_account(scope):
    account = client("sts", scope).get_caller_identity()["Account"]
    if account != ACCOUNT:
        raise RuntimeError(f"{scope}: expected local account {ACCOUNT}, got {account}")


def bucket():
    s3 = client("s3", "state")
    try:
        s3.head_bucket(Bucket=BUCKET)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {"404", "NoSuchBucket", "NotFound"}:
            raise
        s3.create_bucket(Bucket=BUCKET)
    if s3.get_bucket_versioning(Bucket=BUCKET).get("Status") != "Enabled":
        s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    print(f"state: {BUCKET}")


def catalog(scope, ec2):
    region, arch, instance_type, _ = OVERLAYS[scope]
    param = f"/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-{arch}"
    ami = client("ssm", scope).get_parameter(Name=param)["Parameter"]["Value"]
    image, = ec2.describe_images(ImageIds=[ami])["Images"]
    shape, = ec2.describe_instance_types(InstanceTypes=[instance_type])["InstanceTypes"]
    if image["Architecture"] != arch or arch not in shape["ProcessorInfo"]["SupportedArchitectures"]:
        raise RuntimeError(f"{scope}: wrong architecture for {ami} or {instance_type}")
    az = region + "a"
    offerings = ec2.describe_instance_type_offerings(
        LocationType="availability-zone",
        Filters=[{"Name": "instance-type", "Values": [instance_type]}, {"Name": "location", "Values": [az]}],
    )["InstanceTypeOfferings"]
    if not any(o["InstanceType"] == instance_type and o["Location"] == az for o in offerings):
        raise RuntimeError(f"{scope}: {instance_type} not offered in {az}")
    return ami, instance_type, az


def network(scope):
    ec2 = client("ec2", scope)
    ami, instance_type, az = catalog(scope, ec2)
    _, _, _, prefix = OVERLAYS[scope]
    fixture = f"curated-ec2-floci-{scope}"
    tagged = {"Name": "tag:Name", "Values": [fixture]}
    tags = [{"Key": "Name", "Value": fixture}]
    vpc_cidr, subnet_cidr = f"{prefix}.0.0/16", f"{prefix}.1.0/24"
    vpcs = ec2.describe_vpcs(Filters=[tagged])["Vpcs"]
    if vpcs:
        vpc, = vpcs
        if vpc["CidrBlock"] != vpc_cidr:
            raise RuntimeError(f"{scope}: tagged VPC has unexpected CIDR")
    else:
        vpc = ec2.create_vpc(
            CidrBlock=vpc_cidr, TagSpecifications=[{"ResourceType": "vpc", "Tags": tags}],
        )["Vpc"]
    vpc_id = vpc["VpcId"]
    subnets = ec2.describe_subnets(Filters=[tagged, {"Name": "vpc-id", "Values": [vpc_id]}])["Subnets"]
    if subnets:
        subnet, = subnets
        if (subnet["CidrBlock"], subnet["AvailabilityZone"], subnet["VpcId"]) != (subnet_cidr, az, vpc_id):
            raise RuntimeError(f"{scope}: tagged subnet has unexpected CIDR, AZ, or VPC")
    else:
        subnet = ec2.create_subnet(
            VpcId=vpc_id, CidrBlock=subnet_cidr, AvailabilityZone=az,
            TagSpecifications=[{"ResourceType": "subnet", "Tags": tags}],
        )["Subnet"]
    subnet_id = subnet["SubnetId"]
    output = WORK / scope / "network.tfvars.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"vpc_id": vpc_id, "subnet_id": subnet_id}, indent=2) + "\n")
    output.with_name("catalog.json").write_text(json.dumps({"ami_id": ami, "instance_type": instance_type}) + "\n")
    print(f"{scope}: {instance_type} {ami} {az} {vpc_id} {subnet_id}")


def configure_profiles():
    path = Path.home() / '.aws' / 'config'
    existing = path.read_text() if path.exists() else ''
    config = configparser.RawConfigParser()
    config.read_string(existing)
    additions = []
    regions = {**{k: v[0] for k, v in OVERLAYS.items()}, 'state': 'us-east-1'}
    for scope, region in regions.items():
        section = f'profile floci-curated-ec2-{scope}'
        expected = {'region': region, 'endpoint_url': ENDPOINT,
                    'aws_access_key_id': 'test', 'aws_secret_access_key': 'test'}
        if config.has_section(section):
            if dict(config[section]) != expected:
                raise SystemExit(f'Refusing to overwrite [{section}] in {path}')
            continue
        additions.append(f'[{section}]\n' + ''.join(f'{k} = {v}\n' for k, v in expected.items()))
    if additions:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, 'a') as stream:
            stream.write(('\n\n' if existing else '') + '\n'.join(additions))
    print(f'Floci AWS profiles ready: {path}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--configure-profiles', action='store_true',
                        help='Append the three loopback profiles to ~/.aws/config if missing.')
    options = parser.parse_args()
    for scope in (*OVERLAYS, "state"):
        check_account(scope)
    if options.configure_profiles:
        configure_profiles()
    bucket()
    for scope in OVERLAYS:
        network(scope)


if __name__ == "__main__":
    main()
