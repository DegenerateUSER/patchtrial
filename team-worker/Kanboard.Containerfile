# Build offline from a preloaded, reviewed Linux ARM64 runtime.
# Context: Kanboard.Containerfile, patchtrial/, benchmarks/, generated/, kanboard-archives/.
# The runtime provides the Python runner, fixed PHP CLI wrapper and /usr/bin/sqlite3.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
WORKDIR /opt/patchtrial/code
USER 0
COPY patchtrial/ ./patchtrial/
COPY benchmarks/ ./benchmarks/
COPY generated/ ./generated/
COPY kanboard-archives/ /opt/patchtrial/kanboard/archives/
RUN chmod -R a+rX /opt/patchtrial/code /opt/patchtrial/kanboard/archives \
    && test -x /opt/patchtrial/runner/bin/python \
    && test -x /opt/patchtrial/kanboard/php \
    && test -x /usr/bin/sqlite3
LABEL io.patchtrial.case="kanboard-5376"
LABEL io.patchtrial.kanboard.capture="patchtrial-kanboard-cli-capture/v2"
USER 10000:10000
ENTRYPOINT ["/opt/patchtrial/runner/bin/python", "-B", "-m", "patchtrial.team_guest_kanboard"]
