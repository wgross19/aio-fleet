"""Render offline CloudFormation stacks for two independently administered accounts.

No API calls. Only the primary can ingest objects. S3 replicates locked versions,
without delete markers. Only recovery can read the backup from Fleet.
"""

import argparse
import json
import re
from pathlib import Path

from aio_fleet.journal import transaction
from aio_fleet.promotion import Hold

PREFIX = "fleet/v1/"
ROLES = {
    "ingest": "archive-ingest",
    "restore": "archive-recovery",
    "read": "registry-publish",
}
SUBJECT = "repo:wgross19@12946247/aio-fleet@1337527082:environment:"
REPLICATOR = "aio-fleet-evidence-replication"


def validate(config):
    if set(config) != {"primary", "backup", "retention_days", "min_remaining_days"}:
        raise Hold("Incomplete archive policy")
    days = config["retention_days"]
    minimum = config["min_remaining_days"]
    if (
        type(days) is not int
        or type(minimum) is not int
        or not 1 <= minimum < days <= 36500
    ):
        raise Hold("Invalid archive retention")
    for side in ("primary", "backup"):
        cfg = config[side]
        if (
            set(cfg) != {"account", "region", "bucket"}
            or not all(isinstance(v, str) for v in cfg.values())
            or not re.fullmatch("[0-9]{12}", cfg["account"])
            or not re.fullmatch("[a-z]{2}-[a-z]+-[1-9][0-9]?", cfg["region"])
            or not re.fullmatch(
                "aio-fleet-[a-z0-9][a-z0-9-]{1,50}[a-z0-9]", cfg["bucket"]
            )
        ):
            raise Hold("Invalid archive target")
    if any(
        config["primary"][k] == config["backup"][k]
        for k in ("account", "region", "bucket")
    ):
        raise Hold("Require separate backup account, region and bucket")
    return transaction(config)


def role_name(purpose):
    if purpose not in ROLES and purpose != "rescue":
        raise Hold("Unknown archive role")
    return "aio-fleet-evidence-" + purpose


def allow(actions, resource, **extras):
    return {"Effect": "Allow", "Action": actions, "Resource": resource, **extras}


def role(name, trust, statements):
    return {
        "Type": "AWS::IAM::Role",
        "Properties": {
            "RoleName": name,
            "MaxSessionDuration": 3600,
            "AssumeRolePolicyDocument": {"Version": "2012-10-17", "Statement": [trust]},
            "Policies": [
                {
                    "PolicyName": "ExactEvidence",
                    "PolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": statements,
                    },
                }
            ],
        },
    }


def render(config, side):
    fingerprint = validate(config)
    if side not in ("primary", "backup"):
        raise Hold("Invalid archive stack")
    current = config[side]
    primary = side == "primary"
    account = current["account"]
    bucket = "arn:aws:s3:::" + current["bucket"]
    target = bucket + "/" + PREFIX + "*"
    remote = "arn:aws:s3:::" + config["backup"]["bucket"]
    other = remote + "/" + PREFIX + "*"
    replication = "arn:aws:iam::" + config["primary"]["account"] + ":role/" + REPLICATOR
    properties = {
        "BucketName": current["bucket"],
        "VersioningConfiguration": {"Status": "Enabled"},
        "ObjectLockEnabled": True,
        "ObjectLockConfiguration": {
            "ObjectLockEnabled": "Enabled",
            "Rule": {
                "DefaultRetention": {
                    "Mode": "COMPLIANCE",
                    "Days": config["retention_days"],
                }
            },
        },
        "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
        "PublicAccessBlockConfiguration": {
            key: True
            for key in (
                "BlockPublicAcls",
                "BlockPublicPolicy",
                "IgnorePublicAcls",
                "RestrictPublicBuckets",
            )
        },
        "BucketEncryption": {
            "ServerSideEncryptionConfiguration": [
                {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
            ]
        },
        "Tags": [{"Key": "FleetPolicy", "Value": fingerprint}],
    }
    resources = {}
    owners = ("ingest", "read") if primary else ("restore", "rescue")
    readers = [
        f"arn:aws:iam::{account}:role/{role_name(purpose)}" for purpose in owners
    ]
    if primary:
        readers.append(replication)
    statements = [
        {
            "Sid": "RequireTLS",
            "Effect": "Deny",
            "Principal": "*",
            "Action": "s3:*",
            "Resource": [bucket, bucket + "/*"],
            "Condition": {"Bool": {"aws:SecureTransport": "false"}},
        },
        {
            "Sid": "NoDeletesOrBypass",
            "Effect": "Deny",
            "Principal": "*",
            "Action": [
                "s3:DeleteObject",
                "s3:DeleteObjectVersion",
                "s3:BypassGovernanceRetention",
                "s3:ReplicateDelete",
            ],
            "Resource": bucket + "/*",
        },
        {
            # An unrelated role in the same account may already have broad S3
            # permissions. A list of Allow statements alone cannot fence it.
            "Sid": "OnlyArchiveReaders",
            "Effect": "Deny",
            "Principal": "*",
            "Action": [
                "s3:GetObject",
                "s3:GetObjectVersion",
                "s3:GetObjectVersionForReplication",
            ],
            "Resource": bucket + "/*",
            "Condition": {"ArnNotEquals": {"aws:PrincipalArn": readers}},
        },
    ]
    if primary:
        statements.append(
            {
                "Sid": "NoReplicationIntoPrimary",
                "Effect": "Deny",
                "Principal": "*",
                "Action": ["s3:ReplicateObject", "s3:ReplicateTags"],
                "Resource": bucket + "/*",
            }
        )
        statements.append(
            {
                "Sid": "OnlyIngestMayUpload",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:PutObject",
                "Resource": bucket + "/*",
                "Condition": {"ArnNotEquals": {"aws:PrincipalArn": readers[0]}},
            }
        )
        statements.append(
            {
                "Sid": "NoUnconditionalWrites",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:PutObject",
                "Resource": target,
                "Condition": {"Null": {"s3:if-none-match": "true"}},
            }
        )
        resources["Replication"] = role(
            REPLICATOR,
            {
                "Effect": "Allow",
                "Principal": {"Service": "s3.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account},
                    "ArnEquals": {"aws:SourceArn": bucket},
                },
            },
            [
                allow(["s3:GetReplicationConfiguration", "s3:ListBucket"], bucket),
                allow(
                    [
                        "s3:GetObjectVersionForReplication",
                        "s3:GetObjectVersionAcl",
                        "s3:GetObjectVersionTagging",
                        "s3:GetObjectRetention",
                        "s3:GetObjectLegalHold",
                    ],
                    target,
                ),
                allow(["s3:ReplicateObject", "s3:ReplicateTags"], other),
            ],
        )
        properties["ReplicationConfiguration"] = {
            "Role": {"Fn::GetAtt": ["Replication", "Arn"]},
            "Rules": [
                {
                    "Id": "Archive",
                    "Priority": 1,
                    "Status": "Enabled",
                    "Filter": {"Prefix": PREFIX},
                    "DeleteMarkerReplication": {"Status": "Disabled"},
                    "Destination": {"Bucket": remote},
                }
            ],
        }
    else:
        # Using the account principal with an exact PrincipalArn condition
        # avoids requiring the replication role to exist at backup creation.
        statements.extend(
            [
                {
                    "Sid": "DenyOtherReplicationWriters",
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": ["s3:ReplicateObject", "s3:ReplicateTags"],
                    "Resource": bucket + "/*",
                    "Condition": {"ArnNotEquals": {"aws:PrincipalArn": replication}},
                },
                allow(
                    ["s3:ReplicateObject", "s3:ReplicateTags"],
                    target,
                    Principal={
                        "AWS": "arn:aws:iam::" + config["primary"]["account"] + ":root"
                    },
                    Condition={"ArnEquals": {"aws:PrincipalArn": replication}},
                    Sid="OnlyNamedReplicationRole",
                ),
                {
                    "Sid": "NoDirectUploads",
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": "s3:PutObject",
                    "Resource": bucket + "/*",
                },
            ]
        )
    resources["Archive"] = {
        "Type": "AWS::S3::Bucket",
        "DeletionPolicy": "Retain",
        "UpdateReplacePolicy": "Retain",
        "Properties": properties,
    }
    resources["Boundary"] = {
        "Type": "AWS::S3::BucketPolicy",
        "DeletionPolicy": "Retain",
        "UpdateReplacePolicy": "Retain",
        "Properties": {
            "Bucket": {"Ref": "Archive"},
            "PolicyDocument": {"Version": "2012-10-17", "Statement": statements},
        },
    }
    for purpose in ("ingest", "read") if primary else ("restore",):
        permissions = ["s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectRetention"]
        if purpose == "ingest":
            permissions.append("s3:PutObject")
        trust = {
            "Effect": "Allow",
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Principal": {
                "Federated": f"arn:aws:iam::{account}:oidc-provider/token.actions.githubusercontent.com"
            },
            "Condition": {
                "StringEquals": {
                    "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                    "token.actions.githubusercontent.com:sub": SUBJECT + ROLES[purpose],
                }
            },
        }
        resources[purpose.title()] = role(
            role_name(purpose),
            trust,
            [
                allow(
                    [
                        "s3:GetBucketVersioning",
                        "s3:GetBucketObjectLockConfiguration",
                        "s3:GetBucketPublicAccessBlock",
                        "s3:GetBucketOwnershipControls",
                        *(["s3:GetReplicationConfiguration"] if primary else []),
                    ],
                    bucket,
                ),
                allow(permissions, target),
            ],
        )
    # Keep recovery possible during a GitHub outage. The recovery account
    # supplies an existing local role when it deploys its stack.
    if not primary:
        resources["Rescue"] = role(
            role_name("rescue"),
            {
                "Effect": "Allow",
                "Action": "sts:AssumeRole",
                "Principal": {
                    "AWS": {
                        "Fn::Sub": "arn:aws:iam::${AWS::AccountId}:role/${RecoveryOperator}"
                    }
                },
            },
            resources["Restore"]["Properties"]["Policies"][0]["PolicyDocument"][
                "Statement"
            ],
        )
    # Stop wrong-account or wrong-region deployments from creating any resources.
    condition = {
        "Fn::And": [
            {"Fn::Equals": [{"Ref": "AWS::AccountId"}, account]},
            {"Fn::Equals": [{"Ref": "AWS::Region"}, current["region"]]},
        ]
    }
    for resource in resources.values():
        resource["Condition"] = "CorrectTarget"
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "Fleet release archive " + side,
        **(
            {}
            if primary
            else {
                "Parameters": {
                    "RecoveryOperator": {
                        "Type": "String",
                        "Description": "Existing independent role name in the backup account",
                        "AllowedPattern": "[a-zA-Z0-9+=,.@_-]{1,64}",
                    }
                }
            }
        ),
        "Conditions": {"CorrectTarget": condition},
        "Resources": resources,
        "Outputs": {"Policy": {"Condition": "CorrectTarget", "Value": fingerprint}},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("side", choices=["primary", "backup"])
    args = parser.parse_args()
    print(json.dumps(render(json.loads(args.config.read_text()), args.side), indent=2))
