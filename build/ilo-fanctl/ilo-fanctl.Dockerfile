# Fan control for a patched iLO 4 (ilo_fanctl.py). Runs as root: /dev/ipmi0 is root-only.
FROM alpine:3
RUN apk add --no-cache ipmitool openssh-client-default python3
COPY ilo_fanctl.py /usr/local/bin/ilo_fanctl.py
ENTRYPOINT ["python3", "-u", "/usr/local/bin/ilo_fanctl.py"]
