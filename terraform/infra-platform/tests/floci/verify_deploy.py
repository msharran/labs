# /// script
# requires-python = ">=3.11"
# dependencies = ["boto3==1.45.8", "botocore==1.45.8"]
# ///
"""Verify the example overlays after applying both with MODE=floci."""

import json
from bootstrap import BUCKET, OVERLAYS, client


def read_state(s3, overlay):
    key = f'templates/curated-ec2/{overlay}.tfstate'
    obj = s3.get_object(Bucket=BUCKET, Key=key)
    with obj['Body'] as stream:
        state = json.load(stream)
    assert obj.get('VersionId'), f'{overlay}: state has no version ID'
    states = s3.list_object_versions(Bucket=BUCKET, Prefix=key)
    assert any(version['Key'] == key for version in states['Versions'])
    return state, obj['VersionId']


def verify_overlay(overlay, state):
    region = OVERLAYS[overlay][0]
    outputs = {name: item['value'] for name, item in state['outputs'].items()}
    target = outputs['deployment_target']
    assert target['region'] == region
    assert target['account_id'] == '000000000000'
    assert outputs['instance_profile_name'] == f'ec2--{overlay}--{region}--guest'
    names = {'api', 'worker'} if overlay == 'dev-east' else {'api'}
    assert set(outputs['instances']) == names
    ec2 = client('ec2', overlay)
    ssm = client('ssm', overlay)
    guest = outputs['guest']
    association = ssm.describe_association(AssociationId=guest['association_id'])['AssociationDescription']
    assert association['Targets'] == [{'Key': 'tag:Ec2Overlay', 'Values': [f'curated-ec2--{overlay}']}]
    assert association['ScheduleExpression'] == 'rate(30 minutes)'
    document = ssm.get_document(Name=association['Name'], DocumentVersion='1')
    command, = json.loads(document['Content'])['mainSteps'][0]['inputs']['runCommand']
    assert 'ansible-playbook -i localhost, playbook.yaml' in command
    assert "base64 -d > 'tasks/mount.yaml'" in command
    groups = outputs['security_group_ids']
    rules = {
        (group['GroupId'], egress, rule['IpProtocol'], rule.get('FromPort'), rule.get('ToPort'), cidr['CidrIp'])
        for group in ec2.describe_security_groups(GroupIds=list(groups.values()))['SecurityGroups']
        for egress, direction in [(False, 'IpPermissions'), (True, 'IpPermissionsEgress')]
        for rule in group[direction] for cidr in rule['IpRanges']
    }
    expected_rules = {(groups['app'], True, 'tcp', 443, 443, '0.0.0.0/0')}
    if overlay == 'dev-east':
        expected_rules.update({(groups['app'], False, 'tcp', 443, 443, '10.0.0.0/8'),
                               (groups['internal'], False, 'tcp', 8443, 8443, '10.0.0.0/8')})
    assert rules == expected_rules, rules
    for key, instance in outputs['instances'].items():
        ident = instance['instance_id']
        result = ec2.describe_instances(InstanceIds=[ident])['Reservations'][0]['Instances'][0]
        assert result['State']['Name'] == 'running' and result['InstanceType'] == instance['instance_type']
        assert result['MetadataOptions']['HttpTokens'] == 'required'
        assert result['Monitoring']['State'] == 'enabled'
        root = next(item['Ebs']['VolumeId'] for item in result['BlockDeviceMappings']
                    if item['DeviceName'] == result['RootDeviceName'])
        assert ec2.describe_volumes(VolumeIds=[root])['Volumes'][0]['Encrypted']
        assert 'PublicIpAddress' not in result
        assert result['IamInstanceProfile']['Arn'].endswith(outputs['instance_profile_name'])
        eni, = ec2.describe_network_interfaces(NetworkInterfaceIds=[instance['primary_eni_id']])['NetworkInterfaces']
        assert eni['Attachment']['DeviceIndex'] == 0 and eni['Attachment']['InstanceId'] == ident
        sg_ids = set(instance['security_group_ids'].values())
        assert {group['GroupId'] for group in eni['Groups']} == sg_ids
        assert len(sg_ids) == (2 if (overlay, key) == ('dev-east', 'api') else 1)
        disks = outputs['data_volumes'][key]
        mounts = [{'volume_id': disk['volume_id'], 'mount_path': disk['mount_path']} for disk in disks.values()]
        manifest = ssm.get_parameter(Name=guest['manifest_parameter_names'][key])['Parameter']
        assert json.loads(manifest['Value']) == {'schema_version': 1, 'instance_id': ident, 'mounts': mounts}
        expected = {'cache': (8, 'gp3', '/mnt/cache'), 'data': (16, 'gp2', '/mnt/app-data')}
        assert set(disks) == (set(expected) if (overlay, key) == ('dev-east', 'api') else set())
        for name, disk in disks.items():
            volume, = ec2.describe_volumes(VolumeIds=[disk['volume_id']])['Volumes']
            assert (volume['Size'], volume['VolumeType'], disk['mount_path']) == expected[name]
            assert volume['Encrypted']
            assert any((a['InstanceId'], a['Device']) == (ident, disk['device_name']) for a in volume['Attachments'])
        print(f"{overlay}/{key}: primary ENI, {len(sg_ids)} SG(s), IMDSv2, profile, {len(disks)} disk(s), "
              f"manifest OK; monitoring readback={result.get('Monitoring', {}).get('State', 'absent')}")
    return {instance['instance_id'] for instance in outputs['instances'].values()}


def main():
    s3 = client('s3', 'state')
    seen_lineages, seen_ids = set(), set()
    for overlay in OVERLAYS:
        state, _ = read_state(s3, overlay)
        assert state['lineage'] not in seen_lineages
        seen_lineages.add(state['lineage'])
        ids = verify_overlay(overlay, state)
        assert not seen_ids.intersection(ids)
        seen_ids.update(ids)
    print('Both overlays use independent lineages in the shared versioned bucket.')
    print('This test does not establish SSM execution, data mounts, or metric delivery.')


if __name__ == '__main__':
    main()
