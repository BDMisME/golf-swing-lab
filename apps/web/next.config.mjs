const apiUpstream = (process.env.API_UPSTREAM_URL || "http://127.0.0.1:28000").replace(/\/+$/, "");

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${apiUpstream}/api/:path*` }];
  },
};

export default nextConfig;
