# Official FA(3) sample invoices (Ministry of Finance)

The 26 sample e-invoices published by the Polish Ministry of Finance for the KSeF FA(3)
structure (schema `1-0E`): "Przykładowe pliki dla struktury logicznej e-Faktury FA(3)",
linked from https://www.gov.pl/web/kas/krajowy-system-e-faktur and downloaded on
2026-11-22 as https://www.gov.pl/attachment/937002fa-c6b5-477d-8b56-22105fa728c2
(`Przykladowe_pliki_FA3.zip`, SHA-256
`41ebd3c57144951c65d68a36fbe433285b5791a86a8bd46cb059503e3f8b1e10`).

Licence: these are official materials of the Ministry of Finance, published publicly.
They are not covered by the repository's MIT licence; as official documents they are
excluded from copyright (art. 4 of the Polish Act on Copyright and Related Rights).

The files are byte-identical to the archive members. Only the names were changed to ASCII:
`FA_3_Przykład_N.xml` / `Fa_3_Przykład_N.xml` → `FA_3_Przyklad_N.xml`. `.gitattributes`
and `.editorconfig` here keep git and editors from changing their line endings and
whitespace. All 26 are valid
against the bundled schema (`digital_mailroom/extraction/ksef/xsd/`); the unit tests check
this. They also serve as parser fixtures. The MF description of each sample
("Opisy przykładów dla struktury logicznej FA(3)", in the same archive) summarised:

| N | Content |
|---|---|
| 1 | plain sale, paid (`FP` = 1; `P_15` is 0.01 off the computed gross) |
| 2, 3 | corrections (`KOR`) |
| 4 | wholesale with a factor and a carrier |
| 5 | correction of buyer data |
| 6, 7 | collective corrections |
| 8 | margin scheme, used goods |
| 9 | leasing, 23% + `zw`, JST buyer (closest to a plain domestic invoice with exemption) |
| 10 | advance invoice (`ZAL`) |
| 11-13 | corrections of advance invoices |
| 14 | settlement invoice (`ROZ`) |
| 15, 16 | simplified invoices (`UPR`) |
| 17 | settlement invoice |
| 18 | correction of a settlement invoice (`KOR_ROZ`) |
| 19 | margin scheme, tourism |
| 20, 21 | EUR / USD invoices |
| 22 | intra-Community supply (`0 WDT`) |
| 23 | export (`0 EX`) |
| 24, 25 | with an attachment (`Zalacznik`) |
| 26 | deposit scheme (`Rozliczenie`) |

## SHA-256

| File | SHA-256 |
|---|---|
| `FA_3_Przyklad_1.xml` | `5fec107e5415c91b357c89a523ec433e75a4d55dfb872b383b5964c7d8896d20` |
| `FA_3_Przyklad_2.xml` | `7b244e212e369e23cc65d04c1cd2c5b9e923ea3c9f7c76bb2de09560a4955f77` |
| `FA_3_Przyklad_3.xml` | `fe4159b3ca9beb872960bc76f295fb13d04a8abdb2586f2490913f9611385a6f` |
| `FA_3_Przyklad_4.xml` | `160194a64dea81e9f4841decc12b929f8f5d806a23b559f991340494431bcf87` |
| `FA_3_Przyklad_5.xml` | `142d6080e718696247fe5cc7b01e791d743c73a7e7a1f6d60ebe668a47c88696` |
| `FA_3_Przyklad_6.xml` | `99a4def14f9922c23fce2f297e08c5c824241d863adfaf19213624b538ecea8c` |
| `FA_3_Przyklad_7.xml` | `df8676b14fb8aa914cce270ebd8f26d6e44eb6a58a48b2c1adb169d7534a844d` |
| `FA_3_Przyklad_8.xml` | `9ea48f19d48c6a76a8485256d21c6ed9937d4fb13c0ef9093b76e2f97a874f92` |
| `FA_3_Przyklad_9.xml` | `a516b3d8dcbc029f6482cff5ef53d32d9849697d4cd992d5cf2e3d9a12b272b6` |
| `FA_3_Przyklad_10.xml` | `b39dee7848e9d46b12368e8942c0ab26a680b59028976dde34f1bc5479b93504` |
| `FA_3_Przyklad_11.xml` | `29cbb54d6b7cdec1807469caf4c5b8cdb421500ae23b78d381cfd49a5e39e8d1` |
| `FA_3_Przyklad_12.xml` | `fb91207c56d28400f5e691e1da0393d37d973c76f28c3ea45c0f250ff8a40ee9` |
| `FA_3_Przyklad_13.xml` | `cd4ee728980c91bd8e61a7d4ccc837d4b390e326564cfb9c68a9aade001452ef` |
| `FA_3_Przyklad_14.xml` | `9253f7ebf7aaf1bc347a710233cd91dc1634f54554dcfa7934c72a310b1316e9` |
| `FA_3_Przyklad_15.xml` | `79c6d43f6d1e263311c0595df928541fe3d15a567dae51c827603956e5ae6beb` |
| `FA_3_Przyklad_16.xml` | `9bf642c712a17f9f955244627a4cdd0453faf6f52e7a9dc672063fbcae70d475` |
| `FA_3_Przyklad_17.xml` | `493cfee0417761ffbad3260d49db3b0822c7f86134bef60bf1da91f868e82493` |
| `FA_3_Przyklad_18.xml` | `0cfe7f22a6a53bd1222d7ce53eba089a724b12985db62e9d06a1511b5857d4cb` |
| `FA_3_Przyklad_19.xml` | `18f8ca89078fdd226faa27df4e5c83fd0c3c0490186fff9c96e943c6e76ea94d` |
| `FA_3_Przyklad_20.xml` | `09b711438c863ad605a99ab92129c74426c9312bae626b26598e6c6713ec068b` |
| `FA_3_Przyklad_21.xml` | `8759ecbb28d7afb84b51ab543a71bcc52b8d1d8d66f8cee3dcc24797280042bb` |
| `FA_3_Przyklad_22.xml` | `6a2cb33ff97af3109c4c352e3ff57f9d8055bd8fcbd53ba98dc43d2ef4def7a1` |
| `FA_3_Przyklad_23.xml` | `c04dfcd750a437c628e874874af512bde2e2bb6cee660916f1a226febecd3131` |
| `FA_3_Przyklad_24.xml` | `0f7b74c6689a2f07f666ced2cec143e3437f9728a3c107a7df327417db0db469` |
| `FA_3_Przyklad_25.xml` | `0923934ef61f1e46146bd09955b326342a9bc7e61519978d4379542ed4acd0c7` |
| `FA_3_Przyklad_26.xml` | `ddcec9500933de144ecdf937c2f42c6ca16fd154472005324d52716718ac2e3d` |
