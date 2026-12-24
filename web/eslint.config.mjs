import next from "eslint-config-next";

const config = [
  ...next,
  {
    rules: {
      // Never render raw HTML from the API or from source documents.
      "react/no-danger": "error",
      "no-console": "error",
    },
  },
  { ignores: ["e2e/**", ".next/**", "node_modules/**", "next-env.d.ts", "coverage/**", "showcase/dist/**", "showcase/public/**"] },
];

export default config;
