# Database Configuration

This folder documents the InfluxDB setup used by the `LibraryDeskSense` project.

## Current contents

The files currently stored here are screenshots related to the database configuration:

- `2.jpg`
- `3.jpg`
- `4.jpg`

## Purpose

The project uses InfluxDB as the central time-series database for storing:

- `desk_telemetry`
- `desk_events`
- `desk_sessions`
- `desk_forecasts`
- `desk_config_changes`

## Runtime service

In Docker Compose, InfluxDB runs as:

- service name: `influxdb`
- image: `influxdb:2.7`
- local port: `8086`
- bucket: `mqtt`
- organization: `myorg`

## Initialization summary

The database is initialized from `docker/docker-compose.yml` with Docker environment variables such as:

- `DOCKER_INFLUXDB_INIT_MODE`
- `DOCKER_INFLUXDB_INIT_USERNAME`
- `DOCKER_INFLUXDB_INIT_PASSWORD`
- `DOCKER_INFLUXDB_INIT_ORG`
- `DOCKER_INFLUXDB_INIT_BUCKET`
- `DOCKER_INFLUXDB_INIT_ADMIN_TOKEN`

## Visual evidence

### InfluxDB setup screenshots

![InfluxDB step 1](2.jpg)

![InfluxDB step 2](3.jpg)

![InfluxDB step 3](4.jpg)

## Recommended improvement

For a stronger repository structure, this folder could later include:

- sample Flux queries
- bucket/schema notes
- exported setup instructions
- sanitized configuration examples without secrets
