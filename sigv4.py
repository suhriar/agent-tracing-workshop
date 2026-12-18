"""Sign OTLP/HTTP requests with SigV4 so spans can go straight to the X-Ray OTLP endpoint.

The OpenTelemetry exporter sends with a requests.Session. Setting session.auth to this
class signs every export request with whatever credentials boto3 finds (CloudShell,
`aws configure`, SSO, an instance role).
"""

import boto3
import requests
from botocore.auth import SigV4Auth as _BotoSigV4
from botocore.awsrequest import AWSRequest


class SigV4Auth(requests.auth.AuthBase):
    def __init__(self, service: str, region: str, credentials=None):
        self.service = service
        self.region = region
        self.credentials = credentials or boto3.Session().get_credentials()
        if self.credentials is None:
            raise RuntimeError("No AWS credentials found. In CloudShell they are already there; on a laptop run `aws configure` or `aws sso login`.")

    def __call__(self, r: requests.PreparedRequest) -> requests.PreparedRequest:
        # Only sign the headers that won't change on the way out. Host is added by botocore.
        headers = {k: v for k, v in r.headers.items() if k.lower() in ("content-type", "content-encoding")}
        aws_request = AWSRequest(method=r.method, url=r.url, data=r.body, headers=headers)
        frozen = self.credentials.get_frozen_credentials() if hasattr(self.credentials, "get_frozen_credentials") else self.credentials
        _BotoSigV4(frozen, self.service, self.region).add_auth(aws_request)
        for name in ("Authorization", "X-Amz-Date", "X-Amz-Security-Token"):
            if name in aws_request.headers:
                r.headers[name] = aws_request.headers[name]
        return r


def signed_session(service: str, region: str, credentials=None) -> requests.Session:
    session = requests.Session()
    session.auth = SigV4Auth(service, region, credentials)
    return session
