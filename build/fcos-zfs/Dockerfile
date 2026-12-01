# https://github.com/coreos/layering-examples/tree/main/build-zfs-module
# The CI workflow sets these from the CoreOS stable stream:
#   FCOS_VERSION=$(curl -s "https://builds.coreos.fedoraproject.org/streams/stable.json" | jq -r '.architectures.x86_64.artifacts.metal.release')
#   BUILDER_VERSION=${FCOS_VERSION%%.*}
ARG BUILDER_VERSION=44

# Base image for the final layer
ARG BASE_IMAGE=quay.io/fedora/fedora-coreos:stable

# We can't use the `uname -r` as it will pick up the host kernel version
FROM ${BASE_IMAGE} AS kernel-query
RUN rpm -qa kernel --queryformat '%{VERSION}-%{RELEASE}.%{ARCH}' | tee /kernel-version.txt

# Using https://openzfs.github.io/openzfs-docs/Developer%20Resources/Custom%20Packages.html
FROM registry.fedoraproject.org/fedora:${BUILDER_VERSION} AS builder
ARG BUILDER_VERSION
COPY --from=kernel-query /kernel-version.txt /kernel-version.txt
WORKDIR /etc/yum.repos.d
RUN curl -L -O https://src.fedoraproject.org/rpms/fedora-repos/raw/f${BUILDER_VERSION}/f/fedora-updates-archive.repo \
    && sed -i 's/enabled=AUTO_VALUE/enabled=true/' fedora-updates-archive.repo
RUN dnf install -y jq dkms gcc make autoconf automake libtool rpm-build libtirpc-devel libblkid-devel \
    libuuid-devel libudev-devel openssl-devel zlib-devel libaio-devel libattr-devel elfutils-libelf-devel \
    kernel-$(cat /kernel-version.txt) kernel-modules-$(cat /kernel-version.txt) kernel-devel-$(cat /kernel-version.txt) \
    python3 python3-devel python3-setuptools python3-cffi libffi-devel git ncompress libcurl-devel
WORKDIR /
# Uses project_id from: https://release-monitoring.org/project/11706/
RUN curl "https://release-monitoring.org/api/v2/versions/?project_id=11706" \
    | jq --raw-output '.stable_versions[0]' | tee /zfs_version.txt
RUN curl -L -O https://github.com/openzfs/zfs/releases/download/zfs-$(cat /zfs_version.txt)/zfs-$(cat /zfs_version.txt).tar.gz \
    && tar xzf zfs-$(cat /zfs_version.txt).tar.gz \
    && mv zfs-$(cat /zfs_version.txt) zfs
WORKDIR /zfs
RUN ./configure -with-linux=/usr/src/kernels/$(cat /kernel-version.txt)/ -with-linux-obj=/usr/src/kernels/$(cat /kernel-version.txt)/ \
    && make -j1 rpm-utils rpm-kmod
RUN ls -al /zfs/*.rpm

# Final layer
FROM ${BASE_IMAGE}

# ZFS
# We install a bunch of RPMs, probably more than needed
# rpm-ostree refuses to run in a container build since FCOS 45; dnf5 is used instead.
COPY --from=builder /zfs/*.rpm /zfs/
RUN rm \
      /zfs/*devel*.rpm \
      /zfs/zfs-test*.rpm \
    && dnf5 install -y \
      /zfs/*.$(rpm -qa kernel --queryformat '%{ARCH}').rpm \
      hdparm \
    # Auto-load ZFS module
    && depmod -a "$(rpm -qa kernel --queryformat '%{VERSION}-%{RELEASE}.%{ARCH}')" \
    && echo "zfs" > /etc/modules-load.d/zfs.conf \
    # We don't want any files on /var
    && dnf5 clean all \
    && rm -rf /var/lib/pcp /var/lib/dnf /var/log/dnf5.log* /var/cache/* /tmp/* \
    && bootc container lint
