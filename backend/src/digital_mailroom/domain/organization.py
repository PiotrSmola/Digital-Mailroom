"""The fictional organisation that receives documents in the demo.

Everything that names the organisation lives here, so renaming it is a one-file change.
"""

from typing import Final

ORGANIZATION_NAME: Final = "Centrum Szkoleń Zawodowych Wektra"

# Placeholder tax identification number (NIP). It is made up but passes the Polish NIP
# checksum, so the invoice rules can treat it as the buyer's NIP.
ORGANIZATION_NIP: Final = "5832741092"

# Made-up postal address (the street name is invented), split the way KSeF FA(3) stores
# addresses: free-text lines, AdresL1 = street and number, AdresL2 = postal code and city.
ORGANIZATION_ADDRESS_LINE1: Final = "ul. Wektorowa 12"
ORGANIZATION_ADDRESS_LINE2: Final = "90-361 Łódź"
ORGANIZATION_CITY: Final = "Łódź"
# ISO 3166-1 alpha-2 (FA(3) KodKraju).
ORGANIZATION_COUNTRY_CODE: Final = "PL"

# Reserved `.example` domain (RFC 2606) used for demo accounts and sample documents.
ORGANIZATION_EMAIL_DOMAIN: Final = "wektra.example"
