#!/bin/sh
# One-time: make merges to main go live by themselves. Run as root on the
# server. Safe to run again, and needed again if the autodeploy files change.
set -eu
cd "$(dirname "$0")"
install -m 755 authortools-autodeploy /usr/local/sbin/authortools-autodeploy
install -m 644 authortools-autodeploy.service authortools-autodeploy.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now authortools-autodeploy.timer
systemctl start authortools-autodeploy.service
systemctl list-timers authortools-autodeploy.timer --no-pager
