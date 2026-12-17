# Fan duty cycle of an HPE iLO as Prometheus metrics (ilo_fans.py). Runs as root: /dev/ipmi0 is root-only.
FROM alpine:3
RUN apk add --no-cache ipmitool python3
COPY ilo_fans.py /usr/local/bin/ilo_fans.py
EXPOSE 9291
ENTRYPOINT ["python3", "/usr/local/bin/ilo_fans.py"]
