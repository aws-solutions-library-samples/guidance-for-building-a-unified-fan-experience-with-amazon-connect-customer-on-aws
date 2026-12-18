# Reporting Security Issues

If you discover a potential security issue in this project, notify AWS Security via the
[vulnerability reporting page](https://aws.amazon.com/security/vulnerability-reporting/)
or at aws-security@amazon.com. Please do **not** create a public GitHub issue.

## Scope note for this sample

This is sample code, for non-production usage. You should work with your security and
legal teams to meet your organizational security, regulatory and compliance requirements
before deployment.

- No public endpoints are created: no Amazon API Gateway, no AWS Lambda function URLs,
  no Amazon CloudFront distribution, no load balancers, no security group ingress and no
  public Amazon S3 buckets.
- All fan data is synthetic and generated locally. Campaign messages can reach only
  plus-addressed variants of an email address you supply, and only after you run a send
  command with an exact confirmation phrase.
- Push notifications run in dry-run mode. Sending requires a code change that names the hash
  of one test device token.
- The demo console listens on 127.0.0.1 only and refuses other addresses. It calls AWS as a scoped
  operator role that can read and dry-run but is denied every send action, and its trace never records
  request or response bodies.
- See [docs/THREAT-MODEL.md](docs/THREAT-MODEL.md) for threats, mitigations and accepted risks.
