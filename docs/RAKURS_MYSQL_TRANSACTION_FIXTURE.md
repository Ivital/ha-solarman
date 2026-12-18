# Isolated transaction acceptance fixture

This is an integration-test-only MySQL 8.0 service in GitHub Actions. It uses fixed synthetic values, two fixture tables, and a fixture-only account with SELECT and INSERT. No RAKURS archive connection, input package parser, production schema mapping, deployment command, or production credentials are present.

Acceptance: successful atomic commit and duplicate batch rejection; rollback of both a prior insert and the transaction marker when a primary-key conflict occurs; UPDATE and DELETE denied to the fixture writer. A committed marker is tested as part of the same transaction. This does not validate production provenance, audit persistence for failed attempts, concurrent recovery, or an actual importer.

The usual release and infrastructure gates are unchanged. The isolated fixture workflow is additional evidence, not authorization to deploy a production writer.
