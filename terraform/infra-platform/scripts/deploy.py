#!/usr/bin/env python3
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = 'curated-ec2'
BASE = ROOT / 'deploy/base'
OVERLAYS = ROOT / 'deploy/overlays' / TEMPLATE
ENDPOINT = 'http://127.0.0.1:14566'


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def run(command, env=None, capture=False):
    return subprocess.run(command, env=env, check=True, text=True,
                          stdout=subprocess.PIPE if capture else None).stdout


def digest(paths):
    sha = hashlib.sha256()
    for path in sorted(paths):
        sha.update(str(path).encode() + b'\0' + hashlib.sha256(path.read_bytes()).digest())
    return sha.hexdigest()


def files(directory):
    return [p for p in directory.rglob('*') if p.is_file()
            and not any(part.startswith('.') or part == '__pycache__' for part in p.relative_to(directory).parts)]


def assembly(root):
    sources = ROOT / 'templates' / TEMPLATE
    for path in (root / 'templates', root / 'modules'):
        if path.exists():
            shutil.rmtree(path)
    for directory in (sources, ROOT / 'modules'):
        for source in files(directory):
            dest = root / source.relative_to(ROOT)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
    target = root / 'templates' / TEMPLATE
    for source in BASE.glob('*.tf'):
        dest = target / source.name
        require(not dest.exists(), f'Base/template file collision: {source.name}')
        shutil.copyfile(source, dest)
    lock = BASE / '.terraform.lock.hcl'
    if lock.exists():
        shutil.copyfile(lock, target / lock.name)
    return target


def environment(mode):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('TF_', 'AWS_'))}
    env.update(TF_IN_AUTOMATION='true', TF_WORKSPACE='default', AWS_EC2_METADATA_DISABLED='true',
               AWS_PAGER='')
    if mode == 'floci':
        env.update(AWS_ENDPOINT_URL=ENDPOINT, NO_PROXY='127.0.0.1,localhost',
                   no_proxy='127.0.0.1,localhost', AWS_ACCESS_KEY_ID='test', AWS_SECRET_ACCESS_KEY='test')
    else:
        for key in ('AWS_CONFIG_FILE', 'AWS_SHARED_CREDENTIALS_FILE', 'AWS_CA_BUNDLE'):
            if key in os.environ:
                env[key] = os.environ[key]
        env['AWS_IGNORE_CONFIGURED_ENDPOINT_URLS'] = 'true'
    return env


def aws(env, profile, region, *args):
    cli = ['aws'] if shutil.which('aws') else ['uvx', '--from', 'awscli', 'aws']
    endpoint = ['--endpoint-url', ENDPOINT] if env.get('AWS_ENDPOINT_URL') else []
    return json.loads(run([*cli, *endpoint, '--profile', profile, '--region', region,
                           '--output', 'json', *args], env, True) or '{}')


def state_settings(backend):
    settings = {}
    for key in ('bucket', 'profile', 'region'):
        values = re.findall(rf'^\s*{key}\s*=\s*"([a-zA-Z0-9_.-]+)"\s*(?:#.*)?$', backend, re.M)
        require(len(values) == 1, f'Set one literal {key} in the common backend file.')
        settings[key] = values[0]
    require(re.search(r'^\s*use_lockfile\s*=\s*true\s*(?:#.*)?$', backend, re.M),
            'The S3 backend must enable use_lockfile.')
    return settings


def selected_target(report):
    variables = {key: value['value'] for key, value in report['variables'].items()}
    prior = report.get('prior_state', {}).get('values', {}).get('outputs', {}).get('deployment_target')
    target = {'account_id': variables['aws_account_id'], 'region': variables['aws_region'],
              'vpc_id': variables['vpc_id'], 'subnet_id': variables['subnet_id']}
    require(prior is None or prior['value'] == target,
            'The existing state belongs to another account, region, VPC, or subnet.')
    return variables, target


def preflight_pairs(env, profile, region, subnet, report, instances):
    launches = [res for res in report.get('resource_changes', [])
                if res['type'] == 'aws_instance' and 'create' in res['change']['actions']]
    if not launches:
        return
    image_ids = sorted({res['change']['after']['ami'] for res in launches})
    instance_types = sorted({res['change']['after']['instance_type'] for res in launches})
    images = aws(env, profile, region, 'ec2', 'describe-images', '--filters',
                 'Name=image-id,Values=' + ','.join(image_ids)).get('Images', [])
    metadata = aws(env, profile, region, 'ec2', 'describe-instance-types', '--filters',
                   'Name=instance-type,Values=' + ','.join(instance_types)).get('InstanceTypes', [])
    offerings = aws(env, profile, region, 'ec2', 'describe-instance-type-offerings',
                    '--location-type', 'availability-zone-id', '--filters',
                    'Name=location,Values=' + subnet['AvailabilityZoneId'],
                    'Name=instance-type,Values=' + ','.join(instance_types)).get('InstanceTypeOfferings', [])
    images = {row['ImageId']: row for row in images}
    types = {row['InstanceType']: row for row in metadata}
    offered = {row['InstanceType'] for row in offerings}
    for item in launches:
        after = item['change']['after']
        image = images.get(after['ami'], {})
        shape = types.get(after['instance_type'], {})
        key = json.loads(item['module_address'].removeprefix('module.ec2[')[:-1])
        arch = instances[key]['arch']
        arch = 'x86_64' if arch == 'amd64' else arch
        boot = image.get('BootMode') or ('uefi' if arch == 'arm64' else 'legacy-bios')
        modes = {'uefi', 'legacy-bios'} if boot == 'uefi-preferred' else {boot}
        require(image.get('State') == 'available' and image.get('Architecture') == arch
                and image.get('RootDeviceType') == 'ebs' and image.get('VirtualizationType') == 'hvm'
                and image.get('EnaSupport') and after['instance_type'] in offered
                and arch in shape.get('ProcessorInfo', {}).get('SupportedArchitectures', [])
                and modes.intersection(shape.get('SupportedBootModes', [])),
                f'{key}: planned AMI/type is no longer available or compatible. Review a fresh plan.')


def check():
    run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', str(ROOT / 'tests'), '-p', 'test_deploy.py'])
    run(['terraform', 'fmt', '-check', '-recursive', 'deploy', 'modules', 'templates'])
    with tempfile.TemporaryDirectory(prefix='curated-ec2-check-') as directory:
        target = assembly(Path(directory))
        env = environment('floci')
        if 'TF_CLI_CONFIG_FILE' in os.environ:
            env['TF_CLI_CONFIG_FILE'] = os.environ['TF_CLI_CONFIG_FILE']
        run(['terraform', f'-chdir={target}', 'init', '-backend=false', '-input=false', '-lockfile=readonly'], env)
        run(['terraform', f'-chdir={target}', 'validate'], env)
        test_dir = target / 'tests'
        if test_dir.exists() and any(test_dir.glob('*.tftest.hcl')):
            run(['terraform', f'-chdir={target}', 'test'], env)
            run([sys.executable, '-m', 'unittest', 'discover', '-s', str(test_dir)], env)


def deploy(command, mode, name, work):
    require(command in ('init', 'plan', 'apply', 'destroy', 'status'), f'Unknown command: {command}')
    env = environment(mode)
    target = work / 'build/templates' / TEMPLATE
    backend = BASE / ('backend.floci.hcl' if mode == 'floci' else 'backend.s3.hcl')
    require(backend.is_file(), 'Create deploy/base/backend.s3.hcl from its .example file first.')
    config = state_settings(backend.read_text())
    state_key = f'templates/{TEMPLATE}/{name}.tfstate'
    env['TF_DATA_DIR'] = str(work / 'tf-data')
    values = OVERLAYS / name / 'terraform.tfvars'
    inputs = [values]
    arguments = [f'-var-file={values}', f'-var=overlay_name={name}']
    if mode == 'floci':
        network = work / 'network.tfvars.json'
        catalog = work / 'catalog.json'
        require(network.is_file() and catalog.is_file(), 'Run the Floci bootstrap before using this overlay.')
        inputs.extend([network, catalog])
        arguments.extend([f'-var-file={network}', f'-var=aws_profile=floci-curated-ec2-{name}',
                          '-var=aws_account_id=000000000000'])
    source_paths = files(ROOT / 'templates' / TEMPLATE) + files(ROOT / 'modules')
    source_paths += [*BASE.glob('*.tf'), backend, *inputs, ROOT / 'scripts/deploy.py']
    for lock in BASE.glob('.terraform.lock.hcl'):
        source_paths.append(lock)
    source_digest = digest(source_paths)
    binding = work / 'backend.json'
    expected = json.dumps({'key': state_key, **config}, sort_keys=True)
    require(not binding.exists() or binding.read_text() == expected,
            'Backend binding changed. Migrate state explicitly; this command does not migrate state.')
    init_digest = work / 'initialized'
    plan = work / 'reviewed.tfplan'
    receipt = work / 'reviewed.json'

    def tf(*args, capture=False):
        return run(['terraform', f'-chdir={target}', *args], env, capture)

    def versioned():
        result = aws(env, config['profile'], config['region'], 's3api', 'get-bucket-versioning',
                     '--bucket', config['bucket'])
        require(result.get('Status') == 'Enabled', 'The state bucket must have versioning enabled.')

    def invalidate():
        plan.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)

    def fingerprint():
        return {'source': source_digest, 'build': digest(files(work / 'build'))}

    if command == 'init':
        versioned()
        invalidate()
        init_digest.unlink(missing_ok=True)
        assembly(work / 'build')
        if mode == 'floci':
            # Floci omits ENA and boot-mode metadata and uses nonstandard AMI IDs.
            # Exercise the real deployment graph with pairs read by the Floci bootstrap.
            pair = json.loads(catalog.read_text())
            (target / 'catalog_override.tf').write_text('locals {\n' +
                '  selection_discovery = {}\n' +
                '  selection = { for name, config in var.instances : name => ' +
                json.dumps(pair) + ' }\n}\n')
            (target / 'floci_override.tf').write_text('''provider "aws" {
  skip_metadata_api_check = true
  s3_use_path_style = true
  endpoints {
    ec2 = "http://127.0.0.1:14566"
    iam = "http://127.0.0.1:14566"
    ssm = "http://127.0.0.1:14566"
    sts = "http://127.0.0.1:14566"
    s3  = "http://127.0.0.1:14566"
  }
}

# Floci does not return the stored DocumentFormat in DescribeDocument.
resource "aws_ssm_document" "guest" {
  lifecycle {
    create_before_destroy = true
    ignore_changes        = [document_format]
  }
}
''')
        tf('init', '-input=false', '-lockfile=readonly', f'-backend-config={backend}', f'-backend-config=key={state_key}')
        binding.write_text(expected)
        init_digest.write_text(json.dumps(fingerprint()))
        return

    require(binding.exists(), 'Run make init first.')
    if command in ('plan', 'apply', 'destroy'):
        require(init_digest.exists() and json.loads(init_digest.read_text()) == fingerprint(),
                'Inputs or Terraform configuration changed. Run make init again.')
    if command == 'plan':
        versioned()
        invalidate()
        destroy = os.environ.get('DESTROY') == '1'
        tf('plan', '-input=false', '-lock-timeout=30s', *arguments, f'-out={plan}',
           *(['-destroy'] if destroy else []))
        selected_target(json.loads(tf('show', '-json', str(plan), capture=True)))
        receipt.write_text(json.dumps({**fingerprint(), 'plan': digest([plan]), 'destroy': destroy}))
        return
    if command == 'status':
        outputs = json.loads(tf('output', '-json', capture=True))
        guest = outputs.get('guest', {}).get('value')
        require(guest is not None, 'No guest output. Apply the overlay first.')
        profile = outputs['deployment_profile']['value']
        status = importlib.util.spec_from_file_location('guest_status', target / 'guest/status.py')
        module = importlib.util.module_from_spec(status)
        status.loader.exec_module(module)
        return module.main(outputs, lambda region, *args: aws(env, profile, region, *args))

    destroy = command == 'destroy'
    plan_command = 'make plan DESTROY=1' if destroy else 'make plan'
    require(plan.is_file() and receipt.is_file(), f'Run {plan_command} first.')
    recorded = json.loads(receipt.read_text())
    require(all(recorded.get(k) == v for k, v in {**fingerprint(), 'plan': digest([plan])}.items())
            and type(recorded.get('destroy')) is bool,
            f'The saved plan changed or is stale. Run {plan_command} again.')
    require(recorded['destroy'] is destroy,
            'This is a teardown plan. Use make destroy.' if not destroy
            else 'This is a normal plan. Run make plan DESTROY=1 first.')
    versioned()
    report = json.loads(tf('show', '-json', str(plan), capture=True))
    variables, selected = selected_target(report)
    region, profile = variables['aws_region'], variables['aws_profile']
    identity = aws(env, profile, region, 'sts', 'get-caller-identity')
    require(identity.get('Account') == selected['account_id'], 'Workload AWS account does not match overlay.')
    subnets = aws(env, profile, region, 'ec2', 'describe-subnets', '--subnet-ids', selected['subnet_id'])
    require(len(subnets.get('Subnets', [])) == 1 and subnets['Subnets'][0]['VpcId'] == selected['vpc_id'],
            'Subnet does not belong to overlay VPC.')
    if mode == 'aws':
        preflight_pairs(env, profile, region, subnets['Subnets'][0], report, variables['instances'])
    destructive = {item['address'] for item in report.get('resource_changes', [])
                   if item['mode'] == 'managed' and item['type'] == 'aws_ebs_volume'
                   and 'delete' in item['change']['actions']}
    approved = set(shlex.split(os.environ.get('APPROVE_DISK_DELETES', '')))
    require(destructive == approved,
            'Disk deletion approval must match exactly these Terraform addresses: ' + repr(sorted(destructive)))
    tf('show', str(plan))
    try:
        if destroy or mode != 'floci' or os.environ.get('CONFIRM') != '1':
            kind = 'teardown ' if destroy else ''
            require(input(f'Apply this saved {kind}plan to {mode}/{name}? [yes/no] ') == 'yes', 'Canceled.')
        tf('apply', '-input=false', '-lock-timeout=30s', str(plan))
    finally:
        invalidate()


def main():
    command = sys.argv[1]
    os.umask(0o077)
    if command == 'check':
        check()
        return
    mode = os.environ.get('MODE') or 'aws'
    require(mode in ('aws', 'floci'), 'MODE must be aws or floci.')
    name = os.environ.get('OVERLAY', '').removeprefix(f'deploy/overlays/{TEMPLATE}/').rstrip('/')
    require(re.fullmatch(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*', name) and len(name) <= 24
            and (OVERLAYS / name / 'terraform.tfvars').is_file(), 'Select an existing overlay with OVERLAY=<name>.')
    work = ROOT / '.work' / mode / name
    work.mkdir(parents=True, exist_ok=True)
    with (work / 'run.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return deploy(command, mode, name, work)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (subprocess.CalledProcessError, EOFError, OSError, ValueError, KeyError) as err:
        raise SystemExit(str(err)) from None
