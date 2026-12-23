# mudlark

A general purpose utility for people who dig.

mudlark is a small command-line collection tool for researchers, artists and investigative practitioners working with digital source material.

Originally developed for the acquisition of environmental survey data, it collects local files and HTTP responses into a portable archive, maintaining a record of each encounter with the source.

## Installation

Linux / Python 3.12 / [uv](https://docs.astral.sh/uv)

Download the wheel from [releases](../../releases) and install with

```sh
uv tool install .mudlark-0.1.0-py3-none-any.whl
```

Alternatively, from a local checkout

```sh
uv tool install .
```
```sh
mudlark --help
```

## Use

Collection jobs are defined in yaml. See [examples](examples/).<sup>†</sup>

The following assumes you're working from the repository root.

```sh
mudlark collect --config examples/quahog.yaml
```
<p align="center">
<img src="./assets/quahogledger.png" alt="quahog.yaml(PROOF!)" width="500" />
</p>

```sh
mudlark verify --archive-root sandbox/archive --case demo
```
Both commands accept `--json` for integration with other research tools.

<sup>† The local example expects an MP4 in <code>sandbox/inbox/</code>. The original is not distributed with mudlark.</sup>

## On Record

Originals are streamed into a content-addressed archive and identified by their SHA-256 digest. An append-only ledger records the source, attribution, licence and circumstances of each acquisition.

```text
└─case/
  ├─ manifest.jsonl
  └─ source/
     └─ <sha256>.blob
```

Repeated acquisitions of identical material under the same case and source share a single original while maintaining separate records.

Collections can be relocated, verified offline and passed on to downstream cataloguing, analysis and visualisation workflows.

## Probe

The accompanying C++ utility `probe` identifies and hashes individual files within ZIP archives without extracting them to disk.

> [!NOTE]
> Requires make, pkg-config, linarchive, OpenSSL and a C++20 compiler.

From a local checkout:

```sh
make probe
make install
```

```sh
mudlark probe delivery.zip
```
<p align="center">
<img src="./assets/probe.png" alt="mudlark-probe(PROOF!)" width="500" />
</p>

All three commands accept `--json` for complete member inventory and digests.

## In Development

- Resumable transfers and conditional GETs
- Concurrent acquisition
- HTML and JavaScript-rendered page acquisition
- Browser automation and STAC discovery
- Archive extraction and member-level comparison
- Interactive terminal interface

Longer-term development concerns resource histories, curatorial export and the preservation of research trails, allowing material to be traced back thorugh the circumstances of its discovery.

[Performance Measurements](bench/)

## Licence

[MIT](LICENSE)


---


ground-bureau / research & development
