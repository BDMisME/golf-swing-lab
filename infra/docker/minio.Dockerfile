FROM golang:1.24-alpine AS builder
RUN CGO_ENABLED=0 GOBIN=/usr/local/bin go install github.com/minio/minio@v0.0.0-20260212201848-7aac2a2c5b7c

FROM alpine:3.23
RUN apk add --no-cache ca-certificates
COPY --from=builder /usr/local/bin/minio /usr/local/bin/minio
ENV MINIO_UPDATE=off
ENTRYPOINT ["/usr/local/bin/minio"]
CMD ["server", "/data", "--console-address", ":9001"]
