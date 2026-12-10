import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  experimental: {
    // Reading a scanned document can take minutes; the proxy default is 30 seconds.
    proxyTimeout: 600_000,
  },
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: "http://127.0.0.1:8000/api/:path*",
      },
    ];
  },
};

export default nextConfig;
