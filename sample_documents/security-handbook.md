# Halden security handbook

# Access reviews
Managers review access for every direct report once per quarter. Access that is not confirmed within 14 days is removed automatically. Privileged access requires hardware keys.

# Secrets
Secrets live in the central vault and rotate every 90 days. Secrets must never be committed to source control. A leaked secret is revoked within one hour of discovery.

# Incident severity
Severity 1 means customer data is exposed or checkout is unavailable. Severity 1 incidents page the on-call engineer and the duty director, and the first update is due within 15 minutes. Severity 2 incidents need a first update within 60 minutes.

# Vendor access
Vendors receive time-boxed accounts that expire after 30 days. Vendor sessions on production systems are recorded.

# Laptop policy
Laptops use full-disk encryption and lock after five minutes of inactivity.
