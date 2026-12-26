import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from selection_lookup import lookup


IMAGE = {
    "ImageId": "ami-12345678",
    "Architecture": "arm64",
    "State": "available",
    "RootDeviceType": "ebs",
    "VirtualizationType": "hvm",
    "EnaSupport": True,
}
PREFERRED_TYPE = "m7g.large"
FALLBACK_TYPE = "m6g.large"
TYPE_METADATA = {
    "InstanceType": FALLBACK_TYPE,
    "SupportedBootModes": ["uefi"],
    "ProcessorInfo": {"SupportedArchitectures": ["arm64"]},
    "SupportedUsageClasses": ["on-demand"],
}
QUERY = {
    "account_id": "111122223333",
    "profile": "unit-test",
    "region": "us-east-1",
    "requests": json.dumps({
        "api": {"arch": "arm64", "custom_ami": IMAGE["ImageId"], "candidates": [PREFERRED_TYPE, FALLBACK_TYPE]}
    }),
}


class SelectionLookupTest(unittest.TestCase):
    def run_lookup(self, images=(), types=(TYPE_METADATA,), account=QUERY["account_id"],
                   failure=None, version="aws-cli/2.34.0"):
        def aws(command, **kwargs):
            if command == ["aws", "--version"]:
                return subprocess.CompletedProcess(command, 0, version, "")
            self.assertTrue(version.startswith("aws-cli/2."), "An unsupported CLI must not call AWS")
            self.assertEqual(command[:5], ["aws", "--profile", "unit-test", "--region", "us-east-1"])
            if "get-caller-identity" in command:
                response = {"Account": account}
            elif "describe-instance-types" in command:
                self.assertIn("--include-unsupported-in-region", command)
                self.assertNotIn("--instance-types", command)
                self.assertIn("--filters", command)
                self.assertEqual(json.loads(command[-1]), [{"Name": "instance-type", "Values": [FALLBACK_TYPE, PREFERRED_TYPE]}])
                if failure == "describe-instance-types":
                    return subprocess.CompletedProcess(command, 254, "", "AccessDenied")
                response = {"InstanceTypes": types}
            else:
                self.assertIn("describe-images", command)
                self.assertNotIn("--image-ids", command)
                self.assertNotIn("--owners", command)
                self.assertEqual(json.loads(command[-1]), [{"Name": "image-id", "Values": [IMAGE["ImageId"]]}])
                if failure == "describe-images":
                    return subprocess.CompletedProcess(command, 254, "", "AccessDenied")
                response = {"Images": images}
            return subprocess.CompletedProcess(command, 0, json.dumps(response), "")

        with patch("selection_lookup.subprocess.run", side_effect=aws):
            return lookup(QUERY)

    def test_empty_and_unavailable_allow_default(self):
        self.assertEqual(self.run_lookup()["custom_images"], {})
        self.assertEqual(self.run_lookup([dict(IMAGE, State="pending")])["custom_images"], {})

    def test_missing_preferred_type_preserves_fallback_and_custom_ami(self):
        self.assertEqual(self.run_lookup([IMAGE]), {
            "boot_modes": {FALLBACK_TYPE: ["uefi"]},
            "type_issues": {"api": {PREFERRED_TYPE: "instance type metadata not returned"}},
            "custom_images": {"api": {"ami_id": IMAGE["ImageId"], "boot_mode": ""}},
        })

    def test_empty_type_result_is_not_an_incompatible_ami(self):
        catalog = self.run_lookup([IMAGE], types=[])
        self.assertEqual(catalog["boot_modes"], {})
        self.assertEqual(set(catalog["type_issues"]["api"]), {PREFERRED_TYPE, FALLBACK_TYPE})
        self.assertIn("api", catalog["custom_images"])

    def test_unusable_metadata_does_not_block_fallback(self):
        for fields, issue in (
            ({"SupportedBootModes": None}, "missing or unsupported boot mode metadata"),
            ({"ProcessorInfo": {"SupportedArchitectures": ["x86_64"]}}, "metadata lacks arm64 support"),
            ({"SupportedUsageClasses": ["spot"]}, "metadata lacks on-demand support"),
        ):
            with self.subTest(fields=fields):
                preferred = dict(TYPE_METADATA, InstanceType=PREFERRED_TYPE, **fields)
                catalog = self.run_lookup(types=[preferred, TYPE_METADATA])
                self.assertEqual(catalog["boot_modes"], {FALLBACK_TYPE: ["uefi"]})
                self.assertEqual(catalog["type_issues"]["api"], {PREFERRED_TYPE: issue})

    def test_available_does_not_depend_on_owner(self):
        for account in (QUERY["account_id"], "444455556666"):
            with self.subTest(account=account):
                self.assertEqual(self.run_lookup([dict(IMAGE, OwnerId=account)])["custom_images"], {
                    "api": {"ami_id": IMAGE["ImageId"], "boot_mode": ""},
                })

    def test_incompatible_pending_image_does_not_allow_default(self):
        with self.assertRaisesRegex(ValueError, "api: incompatible custom AMI"):
            self.run_lookup([dict(IMAGE, State="pending", BootMode="legacy-bios")])

    def test_conflicting_lookup_does_not_allow_default(self):
        with self.assertRaisesRegex(ValueError, "duplicate ImageId"):
            self.run_lookup([IMAGE, IMAGE])

    def test_api_failure_does_not_allow_default(self):
        for action in ("describe-instance-types", "describe-images"):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, f"{action} failed: AccessDenied"):
                self.run_lookup(failure=action)

    def test_cli_v1_is_rejected_before_aws_calls(self):
        with self.assertRaisesRegex(ValueError, "AWS CLI v2 is required"):
            self.run_lookup(version="aws-cli/1.42.0")

    def test_wrong_account_stops(self):
        with self.assertRaisesRegex(ValueError, "account does not match"):
            self.run_lookup(account="444455556666")
