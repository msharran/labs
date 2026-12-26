"""Read `terraform output -json` on stdin; use the operator's AWS CLI profile."""
import datetime as dt
import json
import os
import subprocess
import sys


def aws(region, *args):
    result = subprocess.run(['aws', '--region', region, '--output', 'json', *args],
                            env={**os.environ, 'AWS_PAGER': ''}, stdin=subprocess.DEVNULL,
                            text=True, stdout=subprocess.PIPE, check=True, timeout=45)
    return json.loads(result.stdout)


def timestamp(value):
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value, dt.timezone.utc)
    if value:
        return dt.datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(dt.timezone.utc)
    return None


def main(outputs, aws=aws):
    guest = outputs['guest']['value']
    instances = outputs['instances']['value']
    region = guest['aws_region']
    account = aws(region, 'sts', 'get-caller-identity')['Account']
    if account != guest['aws_account_id']:
        raise ValueError(f'AWS account mismatch: expected {guest["aws_account_id"]}, got {account}')
    descriptions = aws(region, 'ssm', 'describe-parameters', '--parameter-filters',
                       f'Key=Path,Option=OneLevel,Values={guest["manifest_prefix"]}')
    modified = {row['Name']: timestamp(row.get('LastModifiedDate')) for row in descriptions['Parameters']}
    ids = [instance['instance_id'] for instance in instances.values()]
    ping = {}
    for offset in range(0, len(ids), 20):
        info = aws(region, 'ssm', 'describe-instance-information', '--filters',
                   'Key=InstanceIds,Values=' + ','.join(ids[offset:offset + 20]))
        ping.update((row['InstanceId'], row['PingStatus']) for row in info['InstanceInformationList'])
    ready = True
    for key, instance in sorted(instances.items()):
        instance_id = instance['instance_id']
        last, state, freshness = None, 'unregistered', 'unknown'
        if instance_id in ping:
            results = aws(region, 'ssm', 'describe-instance-associations-status', '--instance-id', instance_id)
            association = guest['association_id']
            dates = [(timestamp(row.get('ExecutionDate')), row.get('Status', 'unknown'))
                     for row in results['InstanceAssociationStatusInfos'] if row['AssociationId'] == association]
            latest = max(dates, key=lambda row: row[0] or dt.datetime.min.replace(tzinfo=dt.timezone.utc), default=None)
            last, status = latest or (None, 'no result')
            changed = modified.get(guest['manifest_parameter_names'][key])
            if last and changed:
                freshness = 'stale' if last < changed else 'current'
            state = status if ping[instance_id] == 'Online' else f'offline (last: {status})'
        print(f'{key} {instance_id}: {state}; executed={last.isoformat() if last else "-"}; freshness={freshness}')
        ready &= state == 'Success' and freshness == 'current'
    return int(not ready)


if __name__ == '__main__':
    try:
        sys.exit(main(json.load(sys.stdin)))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
