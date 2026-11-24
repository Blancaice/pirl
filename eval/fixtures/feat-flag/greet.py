"""Tiny greeting CLI."""

import argparse


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="world")
    args = parser.parse_args(argv)
    return f"hello {args.name}"
