"""The fictional organisation that receives documents in the demo.

Everything that names the organisation lives here, so renaming it is a one-file change.
"""

from typing import Final

ORGANIZATION_NAME: Final = "Centrum Szkoleń Zawodowych Wektra"

# Placeholder tax identification number (NIP). It is made up but passes the Polish NIP
# checksum, so the invoice rules can treat it as the buyer's NIP.
ORGANIZATION_NIP: Final = "5832741092"

# Reserved `.example` domain (RFC 2606) used for demo accounts and sample documents.
ORGANIZATION_EMAIL_DOMAIN: Final = "wektra.example"
