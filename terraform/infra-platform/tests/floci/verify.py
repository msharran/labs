# /// script
# requires-python = ">=3.11"
# dependencies = ["boto3==1.45.8", "botocore==1.45.8"]
# ///
"""Probe Floci APIs without touching Terraform state or deployed resources.

Run after bootstrap: PYTHONDONTWRITEBYTECODE=1 uv run tests/floci/verify.py
"""

from contextlib import ExitStack
import json
from uuid import uuid4

from botocore.exceptions import ClientError

from bootstrap import BUCKET, OVERLAYS, WORK, catalog, check_account, client

WAITER = {"Delay": 2, "MaxAttempts": 30}


def expect_error(code, call, **kwargs):
    try:
        result = call(**kwargs)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != code:
            raise
        return
    raise RuntimeError(f"{call.__name__}: expected {code}, got HTTP {result['ResponseMetadata']['HTTPStatusCode']}")


def verify_state():
    s3 = client("s3", "state")
    if s3.get_bucket_versioning(Bucket=BUCKET).get("Status") != "Enabled":
        raise RuntimeError(f"versioning is not enabled for {BUCKET}")
    key = f"api-probe/{uuid4().hex}.tflock"
    put = {"Bucket": BUCKET, "Key": key, "Body": b"probe", "IfNoneMatch": "*"}
    created = s3.put_object(**put)
    try:
        expect_error("PreconditionFailed", s3.put_object, **put)
        with s3.get_object(Bucket=BUCKET, Key=key)["Body"] as body:
            if body.read() != b"probe":
                raise RuntimeError("state lock object read returned the wrong content")
    finally:
        s3.delete_object(Bucket=BUCKET, Key=key, VersionId=created["VersionId"])
    expect_error("404", s3.head_object, Bucket=BUCKET, Key=key)
    print("state: versioning and conditional lock create/read/delete OK")


def terminate(ec2, instance_id):
    ec2.terminate_instances(InstanceIds=[instance_id])
    ec2.get_waiter("instance_terminated").wait(InstanceIds=[instance_id], WaiterConfig=WAITER)


def detach(ec2, volume_id, instance_id):
    ec2.detach_volume(VolumeId=volume_id, InstanceId=instance_id)
    ec2.get_waiter("volume_available").wait(VolumeIds=[volume_id], WaiterConfig=WAITER)


def instance_profile(scope, name, cleanup):
    iam = client("iam", scope)
    policy = json.dumps({"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "ec2.amazonaws.com"},
    }]})
    iam.create_role(RoleName=name, AssumeRolePolicyDocument=policy)
    cleanup.callback(iam.delete_role, RoleName=name)
    args = {"RoleName": name, "PolicyArn": "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"}
    iam.attach_role_policy(**args)
    cleanup.callback(iam.detach_role_policy, **args)
    iam.create_instance_profile(InstanceProfileName=name)
    cleanup.callback(iam.delete_instance_profile, InstanceProfileName=name)
    args = {"InstanceProfileName": name, "RoleName": name}
    iam.add_role_to_instance_profile(**args)
    cleanup.callback(iam.remove_role_from_instance_profile, **args)
    profile = iam.get_instance_profile(InstanceProfileName=name)["InstanceProfile"]
    if name not in {role["RoleName"] for role in profile["Roles"]}:
        raise RuntimeError(f"{scope}: IAM instance profile does not contain its role")


def guest_metadata(scope, name, instance_id, cleanup):
    ssm = client("ssm", scope)
    manifest = f"/curated-ec2-floci-probe/{name}/{instance_id}"
    ssm.put_parameter(Name=manifest, Type="String", Value=instance_id)
    cleanup.callback(ssm.delete_parameter, Name=manifest)
    if ssm.get_parameter(Name=manifest)["Parameter"]["Value"] != instance_id:
        raise RuntimeError(f"{scope}: SSM parameter readback did not match")
    content = {"schemaVersion": "2.2", "mainSteps": [{
        "action": "aws:runShellScript", "name": "probe", "inputs": {"runCommand": ["true"]},
    }]}
    ssm.create_document(Name=name, DocumentType="Command", DocumentFormat="JSON", Content=json.dumps(content))
    cleanup.callback(ssm.delete_document, Name=name)
    association = ssm.create_association(
        Name=name, AssociationName=name, ScheduleExpression="rate(30 minutes)",
        Targets=[{"Key": "tag:Name", "Values": [name]}],
    )["AssociationDescription"]["AssociationId"]
    cleanup.callback(ssm.delete_association, AssociationId=association)
    ssm.describe_association(AssociationId=association)


def verify_ec2(scope):
    ec2 = client("ec2", scope)
    ami, instance_type, az = catalog(scope, ec2)
    network = json.loads((WORK / scope / "network.tfvars.json").read_text())
    vpc_id, subnet_id = network["vpc_id"], network["subnet_id"]
    vpc, = ec2.describe_vpcs(VpcIds=[vpc_id])["Vpcs"]
    subnet, = ec2.describe_subnets(SubnetIds=[subnet_id])["Subnets"]
    if vpc["VpcId"] != subnet["VpcId"] or subnet["AvailabilityZone"] != az:
        raise RuntimeError(f"{scope}: network does not match the bootstrap fixture")
    print(f"{scope}: plan reads OK ({ami}, {instance_type}, {az})", flush=True)

    name = f"curated-ec2-floci-probe-{uuid4().hex[:12]}"
    with ExitStack() as cleanup:
        instance_profile(scope, name, cleanup)
        sg = ec2.create_security_group(GroupName=name, Description="Floci API probe", VpcId=vpc_id)["GroupId"]
        cleanup.callback(ec2.delete_security_group, GroupId=sg)
        rules = ec2.authorize_security_group_ingress(GroupId=sg, IpPermissions=[{
            "IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
            "IpRanges": [{"CidrIp": "10.0.0.0/8"}],
        }])["SecurityGroupRules"]
        rule, = rules
        cleanup.callback(ec2.revoke_security_group_ingress, GroupId=sg,
                         SecurityGroupRuleIds=[rule["SecurityGroupRuleId"]])
        eni = ec2.create_network_interface(SubnetId=subnet_id, Groups=[sg], Description=name)
        eni_id = eni["NetworkInterface"]["NetworkInterfaceId"]
        cleanup.callback(ec2.delete_network_interface, NetworkInterfaceId=eni_id)
        launch = {
            "ImageId": ami, "InstanceType": instance_type, "MinCount": 1, "MaxCount": 1,
            "NetworkInterfaces": [{"NetworkInterfaceId": eni_id, "DeviceIndex": 0, "DeleteOnTermination": False}],
            "MetadataOptions": {"HttpTokens": "required", "HttpPutResponseHopLimit": 1},
            "Monitoring": {"Enabled": True},
            "IamInstanceProfile": {"Name": name},
            "BlockDeviceMappings": [{"DeviceName": "/dev/xvda", "Ebs": {"Encrypted": True, "DeleteOnTermination": True}}],
            "TagSpecifications": [{"ResourceType": "instance", "Tags": [{"Key": "Name", "Value": name}]}],
        }
        instance, = ec2.run_instances(**launch)["Instances"]
        instance_id = instance["InstanceId"]
        cleanup.callback(terminate, ec2, instance_id)
        ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id], WaiterConfig=WAITER)
        found, = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"]
        if found["InstanceType"] != instance_type or found["ImageId"] != ami:
            raise RuntimeError(f"{scope}: DescribeInstances returned the wrong instance type or AMI")
        tokens = found.get("MetadataOptions", {}).get("HttpTokens")
        if tokens != "required":
            raise RuntimeError(f"{scope}: DescribeInstances did not report IMDSv2 enforcement")
        monitoring = found.get("Monitoring", {}).get("State")
        if monitoring != "enabled":
            ec2.monitor_instances(InstanceIds=[instance_id])
            current, = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"]
            fixed = current.get("Monitoring", {}).get("State")
            print(f"{scope}: LIMIT: RunInstances requested detailed monitoring, read back {monitoring}; "
                  f"after MonitorInstances: {fixed}", flush=True)

        volume_id = ec2.create_volume(AvailabilityZone=az, Size=8, VolumeType="gp3", Encrypted=True)["VolumeId"]
        cleanup.callback(ec2.delete_volume, VolumeId=volume_id)
        ec2.get_waiter("volume_available").wait(VolumeIds=[volume_id], WaiterConfig=WAITER)
        ec2.attach_volume(VolumeId=volume_id, InstanceId=instance_id, Device="/dev/sdf")
        cleanup.callback(detach, ec2, volume_id, instance_id)
        ec2.get_waiter("volume_in_use").wait(VolumeIds=[volume_id], WaiterConfig=WAITER)
        volume, = ec2.describe_volumes(VolumeIds=[volume_id])["Volumes"]
        if not volume["Encrypted"] or not any(a["InstanceId"] == instance_id for a in volume["Attachments"]):
            raise RuntimeError(f"{scope}: DescribeVolumes did not show an encrypted, attached data volume")
        roots = [mapping["Ebs"]["VolumeId"] for mapping in found["BlockDeviceMappings"]
                 if mapping["DeviceName"] == found.get("RootDeviceName")]
        roots_info = ec2.describe_volumes(VolumeIds=roots)["Volumes"] if roots else []
        if len(roots_info) != 1 or not roots_info[0].get("Encrypted"):
            raise RuntimeError(f"{scope}: DescribeVolumes did not report an encrypted root volume")
        guest_metadata(scope, name, instance_id, cleanup)
    print(f"{scope}: EC2, IAM, and SSM create/read/destroy OK", flush=True)


def main():
    for scope in (*OVERLAYS, "state"):
        check_account(scope)
    verify_state()
    for scope in OVERLAYS:
        verify_ec2(scope)


if __name__ == "__main__":
    main()
