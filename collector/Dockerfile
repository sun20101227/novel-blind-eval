FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /src
# Fixed source revision, not a floating release binary. Retain corresponding source.
ADD https://github.com/freeok/so-novel/archive/76150dbd2827b4de97cde83cffb3ee367bc9be3a.tar.gz /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 -C /src
ARG TARGETARCH
RUN case "$TARGETARCH" in amd64) profile=linux-x64 ;; arm64) profile=linux-arm64 ;; *) exit 1 ;; esac \
    && mvn -B -P"$profile" -DskipTests compile assembly:single

FROM eclipse-temurin:21-jre-jammy
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-cryptography && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10002 collector && mkdir /work && chown collector /work
COPY --from=build /src/target/app-jar-with-dependencies.jar /opt/sonovel/app.jar
COPY --from=build /src/bundle/config.ini /opt/sonovel/config.ini
COPY --from=build /src/bundle/rules /opt/sonovel/rules
# AGPL license and exact corresponding upstream source stay with the image.
COPY --from=build /src /opt/sonovel-source
COPY collector/service.py /opt/collector/service.py
COPY collector/fanqie.py collector/net.py /opt/collector/
# Detect missing modules/dependencies during build, before replacing a collector.
RUN cd /opt/collector && python3 -B -c "import service, fanqie, net; assert fanqie.Cipher is not None"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER collector
WORKDIR /work
EXPOSE 8787
CMD ["python3", "-B", "/opt/collector/service.py"]
