#!/bin/bash
podman build -t docker.io/cshabazian/proxyconfig:latest -f Containerfile .
podman push docker.io/cshabazian/proxyconfig:latest
