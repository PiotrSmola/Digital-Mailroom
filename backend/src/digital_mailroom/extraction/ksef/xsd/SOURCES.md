# FA(3) schema closure: sources

Production KSeF FA(3) schema, `wersjaSchemy="1-0E"`, target namespace
`http://crd.gov.pl/wzor/2025/06/25/13775/` (valid for invoices from 2026-02-01), with the
three shared type schemas it imports and includes. Downloaded on 2026-11-22 from the
Ministry of Finance's Central Repository of Electronic Document Templates (CRD).
MF also distributes `schemat.xsd` as `Schemat_FA(3)_v1-0E.xsd`.

Licence: these are official materials of the Ministry of Finance, published publicly.
They are not covered by the repository's MIT licence; as official documents they are
excluded from copyright (art. 4 of the Polish Act on Copyright and Related Rights).

Entry point: `schemat.xsd`. Layout is flat. The files are byte-identical to the
originals, except that each remote `schemaLocation="http://crd.gov.pl/..."` was rewritten
to the bare local file name. No other `xsd:import`, `xsd:include` or `xsd:redefine`
exists in the closure, and no remote `schemaLocation` remains. The only `http://` strings
left are namespace URIs, which are never dereferenced.

| Local file | Original URL | Pulled in by | Change |
|---|---|---|---|
| `schemat.xsd` | https://crd.gov.pl/wzor/2025/06/25/13775/schemat.xsd | entry point | `xsd:import` of StrukturyDanych → local name |
| `StrukturyDanych_v10-0E.xsd` | http://crd.gov.pl/xml/schematy/dziedzinowe/mf/2022/01/05/eD/DefinicjeTypy/StrukturyDanych_v10-0E.xsd | `xsd:import` in `schemat.xsd` | `xsd:include` of ElementarneTypyDanych → local name |
| `ElementarneTypyDanych_v10-0E.xsd` | http://crd.gov.pl/xml/schematy/dziedzinowe/mf/2022/01/05/eD/DefinicjeTypy/ElementarneTypyDanych_v10-0E.xsd | `xsd:include` in StrukturyDanych | `xsd:include` of KodyKrajow → local name |
| `KodyKrajow_v10-0E.xsd` | http://crd.gov.pl/xml/schematy/dziedzinowe/mf/2022/01/05/eD/DefinicjeTypy/KodyKrajow_v10-0E.xsd | `xsd:include` in ElementarneTypyDanych | none |

The files keep their original line endings (`schemat.xsd` LF, `KodyKrajow` CRLF, the other
two CR only). `.gitattributes` here turns off end-of-line conversion and `.editorconfig`
turns off the editor whitespace rules, so the hashes below stay valid in every checkout.

## SHA-256

| File | Original download | Local copy (this directory) |
|---|---|---|
| `schemat.xsd` | `b646b6b525f51adf1bb2545f111fc8ca6e7aa6dd2f98948f1667d3695c06d958` | `f01430dbabf3f67646d4f72e84aef984759cd15a3fcd3a4069c25494496eae6d` |
| `StrukturyDanych_v10-0E.xsd` | `1137ce6e3c11c2b9ef3f05e4e72d6dcd6b4fa94908ea558f2ba15de0259bb2aa` | `cb08348374598e1e716e086c40d740390fb9e1bfa3aba1f4ec4cba0e1ef6d60f` |
| `ElementarneTypyDanych_v10-0E.xsd` | `8a531cb181d3e298d11b28766655ae91fee2d7851440095932ffc82137ed2be1` | `8daf4d3771de200b26b697294cc906a2add3de9acfbbd97f4b1bd4fc0e5ecb2f` |
| `KodyKrajow_v10-0E.xsd` | `1d41a1b3184188f2d20a51d3afde26204dda182ec5dacf018204dcc9870dc644` | same (unchanged) |

The CRD template package for this form also contains `wyroznik.xml`, a XAdES-signed
descriptor with the SHA-256 digest of the original `schemat.xsd`
(`tka2tSX1Gt8bslRfER/Iym56pt0vmJSPFmfTaVwG2Vg=` in base64), which matches the download
above. Only the digest was compared; the signature itself was not verified.
`wyroznik.xml` does not cover the three shared `DefinicjeTypy` files.
