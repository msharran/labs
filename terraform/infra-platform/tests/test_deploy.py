from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import deploy


class SavedPlanTest(unittest.TestCase):
    disk = 'module.ebs["api:data"].aws_ebs_volume.this'
    account = '000000000000'
    vpc = 'vpc-test'

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        base = root / 'deploy/base'
        base.mkdir(parents=True)
        self.backend = base / 'backend.floci.hcl'
        self.backend.write_text('bucket = "state"\nprofile = "test"\nregion = "us-east-1"\nuse_lockfile = true\n')
        overlays = root / 'deploy/overlays' / deploy.TEMPLATE
        self.values = overlays / 'test/terraform.tfvars'
        self.values.parent.mkdir(parents=True)
        self.values.touch()
        source = root / 'templates' / deploy.TEMPLATE / 'main.tf'
        source.parent.mkdir(parents=True)
        source.touch()
        script = root / 'scripts/deploy.py'
        script.parent.mkdir()
        script.touch()
        self.work = root / '.work/floci/test'
        self.work.mkdir(parents=True)
        for filename in ('network.tfvars.json', 'catalog.json'):
            (self.work / filename).write_text('{}')
        self.plan = self.work / 'reviewed.tfplan'
        self.receipt = self.work / 'reviewed.json'
        self.report = {'variables': {key: {'value': value} for key, value in {
            'aws_account_id': self.account, 'aws_region': 'us-east-1', 'aws_profile': 'test',
            'vpc_id': self.vpc, 'subnet_id': 'subnet-test', 'instances': {},
        }.items()}}
        self.responses = {
            'get-bucket-versioning': {'Status': 'Enabled'},
            'get-caller-identity': {'Account': self.account},
            'describe-subnets': {'Subnets': [{'VpcId': self.vpc}]},
        }
        stack.enter_context(patch.multiple(deploy, ROOT=root, BASE=base, OVERLAYS=overlays))
        stack.enter_context(patch.dict(deploy.os.environ, {}, clear=True))
        stack.enter_context(patch('scripts.deploy.shutil.which', return_value='aws'))
        self.mock_run = stack.enter_context(patch('scripts.deploy.subprocess.run', side_effect=self.run_subprocess))
        self.prompt = stack.enter_context(patch('builtins.input', return_value='yes'))
        self.tf_calls = []
        self.fail = None
        self.invoke('init')
        self.tf_calls.clear()

    def run_subprocess(self, command, **kwargs):
        if command[0] == 'aws':
            _, operation, *_ = command[command.index('--output') + 2:]
            return subprocess.CompletedProcess(command, 0, json.dumps(self.responses[operation]))
        self.assertEqual(command[0], 'terraform')
        action, *args = command[2:]
        self.tf_calls.append((action, *args))
        if action == 'plan':
            self.plan.write_bytes(b'new saved plan')
        if action == self.fail:
            raise subprocess.CalledProcessError(1, command)
        stdout = json.dumps(self.report) if action == 'show' and '-json' in args else None
        return subprocess.CompletedProcess(command, 0, stdout)

    def invoke(self, command, **env):
        with patch.dict(deploy.os.environ, env, clear=True):
            deploy.deploy(command, 'floci', 'test', self.work)

    def assert_plan_consumed(self):
        self.assertFalse(self.plan.exists())
        self.assertFalse(self.receipt.exists())

    def test_destroy_applies_saved_teardown_plan_even_without_destroy_flag(self):
        self.report['resource_changes'] = [
            {'address': self.disk, 'type': 'aws_ebs_volume', 'mode': 'managed',
             'change': {'actions': ['delete']}},
        ]
        self.invoke('plan', DESTROY='1')
        self.assertIn('-destroy', self.tf_calls[0])
        self.tf_calls.clear()
        self.invoke('destroy', APPROVE_DISK_DELETES=f"'{self.disk}'", CONFIRM='1')
        self.prompt.assert_called_once_with('Apply this saved teardown plan to floci/test? [yes/no] ')
        self.assertEqual(self.tf_calls, [
            ('show', '-json', str(self.plan)),
            ('show', str(self.plan)),
            ('apply', '-input=false', '-lock-timeout=30s', str(self.plan)),
        ])
        self.assert_plan_consumed()
        with self.assertRaisesRegex(SystemExit, 'Run make plan DESTROY=1 first'):
            self.invoke('destroy')

    def test_wrong_command_rejects_before_terraform_and_keeps_saved_plan(self):
        for flag, command, message in [('1', 'apply', 'teardown plan'), ('0', 'destroy', 'normal plan')]:
            with self.subTest(command=command):
                self.invoke('plan', DESTROY=flag)
                self.mock_run.reset_mock()
                with self.assertRaisesRegex(SystemExit, message):
                    self.invoke(command, DESTROY='1', CONFIRM='1')
                self.mock_run.assert_not_called()
                self.assertTrue(self.plan.is_file())
                self.assertTrue(self.receipt.is_file())
        self.prompt.assert_not_called()
        self.invoke('apply', CONFIRM='1')
        self.prompt.assert_not_called()
        self.assert_plan_consumed()

    def test_teardown_requires_exact_disk_approval_and_explicit_yes(self):
        self.report['resource_changes'] = [
            {'address': self.disk, 'type': 'aws_ebs_volume', 'mode': 'managed',
             'change': {'actions': ['delete']}},
        ]
        self.invoke('plan', DESTROY='1')
        exact = f"'{self.disk}'"
        for approval in ('', f'{exact} extra'):
            with self.assertRaisesRegex(SystemExit, 'Disk deletion approval must match exactly'):
                self.invoke('destroy', APPROVE_DISK_DELETES=approval, CONFIRM='1')
            self.assertTrue(self.receipt.is_file())
        self.prompt.assert_not_called()
        self.prompt.return_value = 'no'
        with self.assertRaisesRegex(SystemExit, 'Canceled'):
            self.invoke('destroy', APPROVE_DISK_DELETES=exact, CONFIRM='1')
        self.prompt.assert_called_once()
        self.assertNotIn('apply', [call[0] for call in self.tf_calls])
        self.assert_plan_consumed()

    def test_destroy_checks_backend_and_target(self):
        self.invoke('plan', DESTROY='1')
        binding = self.work / 'backend.json'
        expected = binding.read_text()
        binding.write_text('{}')
        with self.assertRaisesRegex(SystemExit, 'Backend binding changed'):
            self.invoke('destroy')
        binding.write_text(expected)
        prior = {'values': {'outputs': {'deployment_target': {'value': {'vpc_id': 'vpc-other'}}}}}
        with patch.dict(self.report, {'prior_state': prior}):
            with self.assertRaisesRegex(SystemExit, 'existing state belongs to another'):
                self.invoke('destroy')
        for operation, bad_response, message in [
            ('get-bucket-versioning', {}, 'versioning enabled'),
            ('get-caller-identity', {'Account': '123456789012'}, 'account does not match'),
            ('describe-subnets', {'Subnets': [{'VpcId': 'vpc-other'}]}, 'Subnet does not belong'),
        ]:
            with self.subTest(operation=operation), patch.dict(self.responses, {operation: bad_response}):
                with self.assertRaisesRegex(SystemExit, message):
                    self.invoke('destroy')
        self.prompt.assert_not_called()
        self.assertNotIn('apply', [call[0] for call in self.tf_calls])
        self.assertTrue(self.receipt.is_file())

    def test_destroy_rejects_changed_config_and_plan(self):
        self.invoke('plan', DESTROY='1')
        self.mock_run.reset_mock()
        self.values.write_text('# changed')
        with self.assertRaisesRegex(SystemExit, 'configuration changed'):
            self.invoke('destroy')
        self.values.write_text('')
        self.plan.write_bytes(b'different plan')
        with self.assertRaisesRegex(SystemExit, 'saved plan changed or is stale'):
            self.invoke('destroy')
        self.mock_run.assert_not_called()
        self.prompt.assert_not_called()

    def test_failed_replan_leaves_no_receipt_and_failed_apply_consumes_saved_plan(self):
        self.invoke('plan', DESTROY='1')
        self.fail = 'plan'
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke('plan', DESTROY='1')
        self.assertFalse(self.receipt.exists())
        with self.assertRaisesRegex(SystemExit, 'Run make plan DESTROY=1 first'):
            self.invoke('destroy')
        self.fail = 'apply'
        self.invoke('plan', DESTROY='1')
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke('destroy')
        self.assert_plan_consumed()
