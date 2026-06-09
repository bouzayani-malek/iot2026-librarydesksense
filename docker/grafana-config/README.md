# Grafana Configuration

This folder documents the Grafana setup used by the `LibraryDeskSense` project.

## Current contents

The files currently stored here are screenshots of the Grafana configuration and dashboard setup process:

- `1.jpg`
- `db-garfana2.jpg`
- `db-garfana3.jpg`
- `db-garfana4.jpg`
- `db-garfana5.jpg`
- `db-garfana6.jpg`
- `db-garfana7.jpg`

## Purpose

Grafana is used to visualize the historical and real-time data stored in InfluxDB, including:

- desk occupancy status
- noise trend over time
- light intensity trend over time
- session duration statistics
- forecasting outputs

## Runtime service

In Docker Compose, Grafana runs as:

- service name: `grafana`
- image: `grafana/grafana:latest`
- local port: `3000`

## Visual evidence

### Grafana setup screenshots

![Grafana step 1](1.jpg)

![Grafana step 2](db-garfana2.jpg)

![Grafana step 3](db-garfana3.jpg)

![Grafana step 4](db-garfana4.jpg)

![Grafana step 5](db-garfana5.jpg)

![Grafana step 6](db-garfana6.jpg)

![Grafana step 7](db-garfana7.jpg)

## Recommended improvement

At the moment, this folder contains visual documentation rather than exportable Grafana provisioning files.

For a stronger final submission, it would be useful to add:

- exported dashboard JSON files
- datasource provisioning files
- a short note describing the final dashboard panels
