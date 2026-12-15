FROM registry.dp.tech/dptech/ubuntu:ubuntu24.04-py3.12
WORKDIR /opt/harness
COPY build/harness.py /opt/harness/harness.py
COPY build/run.sh /opt/harness/run.sh
RUN chmod +x /opt/harness/run.sh /opt/harness/harness.py && mkdir -p /app/outputs
CMD ["/opt/harness/run.sh"]
