# Backend dependency licenses

Third-party Python packages this project depends on (direct and transitive, including the optional
`azure` extra), generated with `pip-licenses --from=mixed` from `uv export` on 2026-12-10 (refreshed after the dependency security upgrade).
No GPL, AGPL, SSPL or EUPL dependencies. MPL-2.0 (`certifi`, `orjson`) is weak copyleft at the file
level and is used unmodified — allowed under the MongoDB Industry Solutions demo policy.

Regenerate: `uv export --no-hashes --format requirements-txt --extra azure --no-dev > /tmp/req.txt &&
uvx --with-requirements /tmp/req.txt pip-licenses --from=mixed --format=markdown --with-urls`.

| Package | Version | License | URL |
|---|---|---|---|
| altair | 6.4.0 | BSD-3-Clause | https://github.com/vega/altair |
| annotated-types | 0.8.0 | MIT | https://github.com/annotated-types/annotated-types |
| anyio | 4.16.0 | MIT | https://anyio.readthedocs.io/en/stable/versionhistory.html |
| attrs | 26.1.0 | MIT | https://www.attrs.org/en/stable/changelog.html |
| azure-core | 1.41.0 | MIT | https://github.com/Azure/azure-sdk-for-python/tree/main/sdk/core/azure-core |
| azure-identity | 1.27.1 | MIT | https://github.com/Azure/azure-sdk-for-python |
| certifi | 2026.11.20 | MPL-2.0; Mozilla Public License 2.0 (MPL 2.0) | https://github.com/certifi/python-certifi |
| cffi | 2.1.1 | MIT-0 | https://cffi.readthedocs.io/en/latest/whatsnew.html |
| charset-normalizer | 3.5.3 | MIT | https://github.com/jawah/charset_normalizer/blob/master/CHANGELOG.md |
| click | 8.5.1 | BSD-3-Clause | https://github.com/pallets/click/ |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause | https://github.com/pyca/cryptography |
| distro | 1.9.0 | Apache-2.0 | https://github.com/python-distro/distro |
| dnspython | 2.9.2 | ISC | https://www.dnspython.org |
| h11 | 0.16.0 | MIT; MIT License | https://github.com/python-hyper/h11 |
| httpcore | 1.0.9 | BSD-3-Clause | https://www.encode.io/httpcore/ |
| httpcore2 | 2.18.1 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| httpx | 0.29.0 | BSD-3-Clause | https://github.com/encode/httpx |
| httpx2 | 2.18.1 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| idna | 3.21 | BSD-3-Clause | https://github.com/kjd/idna |
| itsdangerous | 2.2.0 | BSD License | https://github.com/pallets/itsdangerous/ |
| Jinja2 | 3.1.6 | BSD License | https://github.com/pallets/jinja/ |
| jiter | 0.19.0 | MIT | https://github.com/pydantic/jiter/ |
| jsonpatch | 1.48 | BSD-3-Clause | https://github.com/stefankoegl/python-json-patch |
| jsonpointer | 3.12 | BSD-3-Clause | https://github.com/stefankoegl/python-json-pointer |
| jsonschema | 4.26.0 | MIT | https://github.com/python-jsonschema/jsonschema |
| jsonschema-specifications | 2025.9.1 | MIT | https://github.com/python-jsonschema/jsonschema-specifications |
| langchain | 1.5.3 | MIT; MIT License | https://docs.langchain.com/ |
| langchain-classic | 1.1.0 | MIT; MIT License | https://docs.langchain.com/ |
| langchain-core | 1.9.3 | MIT; MIT License | https://docs.langchain.com/ |
| langchain-mongodb | 0.12.1 | MIT (repository LICENSE) | UNKNOWN |
| langchain-openai | 1.8.8 | MIT; MIT License | https://docs.langchain.com/oss/python/integrations/providers/openai |
| langchain-protocol | 0.0.22 | MIT; MIT License | https://github.com/langchain-ai/agent-protocol/tree/main/streaming |
| langchain-text-splitters | 1.2.0 | MIT; MIT License | https://docs.langchain.com/ |
| langgraph | 1.3.1 | MIT | https://docs.langchain.com/oss/python/langgraph/overview |
| langgraph-checkpoint | 4.3.2 | MIT | https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint |
| langgraph-checkpoint-mongodb | 0.5.1 | MIT (repository LICENSE) | UNKNOWN |
| langgraph-prebuilt | 1.1.3 | MIT | https://github.com/langchain-ai/langgraph/tree/main/libs/prebuilt |
| langgraph-sdk | 0.4.15 | MIT | https://github.com/langchain-ai/langgraph/tree/main/libs/sdk-py |
| langsmith | 0.16.10 | MIT | https://github.com/langchain-ai/langsmith-python |
| lark | 1.3.1 | MIT; MIT License | https://github.com/lark-parser/lark |
| MarkupSafe | 3.0.4 | BSD-3-Clause | https://github.com/pallets/markupsafe/ |
| msal | 1.40.0 | MIT; MIT License | https://github.com/AzureAD/microsoft-authentication-library-for-python |
| msal-extensions | 1.3.1 | MIT License | https://github.com/AzureAD/microsoft-authentication-extensions-for-python/releases |
| narwhals | 2.31.0 | MIT | https://github.com/narwhals-dev/narwhals |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | https://numpy.org |
| openai | 3.66.0 | Apache-2.0 | https://github.com/openai/openai-python |
| orjson | 3.13.0 | MPL-2.0 AND (Apache-2.0 OR MIT) | https://github.com/ijl/orjson |
| ormsgpack | 1.13.1 | Apache-2.0 OR MIT | https://github.com/ormsgpack/ormsgpack |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | https://github.com/pypa/packaging |
| pandas | 3.1.2 | BSD-3-Clause | https://pandas.pydata.org |
| pillow | 13.0.0 | MIT-CMU | https://python-pillow.org |
| protobuf | 7.37.0 | BSD-3-Clause | https://developers.google.com/protocol-buffers/ |
| pyarrow | 26.0.1 | Apache-2.0 | https://arrow.apache.org/ |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| pydantic | 2.14.4 | MIT | https://github.com/pydantic/pydantic |
| pydantic_core | 2.50.5 | MIT | https://github.com/pydantic |
| pydeck | 0.9.3 | Apache-2.0 | https://github.com/visgl/deck.gl/tree/master/bindings/pydeck |
| PyJWT | 2.15.1 | MIT | https://github.com/jpadilla/pyjwt |
| pymongo | 4.20.2 | Apache-2.0 | https://www.mongodb.org |
| pymongo-search-utils | 0.3.1 | Apache-2.0 | http://pymongo-search-utils.readthedocs.org/ |
| python-dateutil | 4.0.0 | BSD-3-Clause | https://github.com/dateutil/dateutil |
| python-dotenv | 1.2.4 | BSD-3-Clause | https://github.com/theskumar/python-dotenv |
| python-multipart | 0.0.34 | Apache-2.0 | https://github.com/Kludex/python-multipart |
| PyYAML | 6.0.4 | MIT; MIT License | https://pyyaml.org/ |
| referencing | 0.37.0 | MIT | https://github.com/python-jsonschema/referencing |
| regex | 2026.12.8 | Apache-2.0 AND CNRI-Python | https://github.com/mrabarnett/mrab-regex |
| requests | 2.34.2 | Apache Software License; Apache-2.0 | https://github.com/psf/requests |
| requests-toolbelt | 1.0.0 | Apache 2.0; Apache Software License | https://toolbelt.readthedocs.io/ |
| rpds-py | 2026.9.1 | MIT | https://github.com/crate-py/rpds |
| sniffio | 1.3.1 | Apache Software License; MIT License; MIT OR Apache-2.0 | https://github.com/python-trio/sniffio |
| SQLAlchemy | 2.1.10 | MIT | https://www.sqlalchemy.org |
| starlette | 1.10.0 | BSD-3-Clause | https://github.com/Kludex/starlette |
| streamlit | 1.68.0 | Apache-2.0 | https://streamlit.io |
| tenacity | 9.2.1 | Apache-2.0 | https://github.com/jd/tenacity |
| tiktoken | 0.14.0 | MIT License | https://github.com/openai/tiktoken |
| truststore | 0.10.5 | MIT | https://github.com/sethmlarson/truststore |
| typing-inspection | 0.4.5 | MIT | https://github.com/pydantic/typing-inspection |
| typing_extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| tzdata | 2026.6 | Apache-2.0 | https://github.com/python/tzdata |
| urllib3 | 2.8.0 | MIT | https://github.com/urllib3/urllib3/blob/main/CHANGES.rst |
| uuid_utils | 0.20.0 | BSD-3-Clause | https://github.com/aminalaee/uuid-utils |
| uvicorn | 0.56.0 | BSD-3-Clause | https://uvicorn.dev/ |
| websockets | 17.4 | BSD-3-Clause | https://github.com/python-websockets/websockets |
| xxhash | 4.1.0 | BSD-2-Clause | https://github.com/ifduyue/python-xxhash |
| zstandard | 0.26.0 | BSD-3-Clause | https://github.com/indygreg/python-zstandard |
