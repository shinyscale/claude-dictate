#!/bin/bash
# Double-click this to start Claude Dictate. macOS asks for Microphone,
# Accessibility and Input Monitoring permission the first time -- grant all
# three. Hold Option+Command, speak, let go: it pastes into whatever you
# were typing in.
cd "$(dirname "$0")"
exec ./venv/bin/python run.py
