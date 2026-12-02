local config = vim.fn.expand("~/.config/nvim/markdownlint.json")

return {
  {
    "mfussenegger/nvim-lint",
    opts = function(_, opts)
      local parse = require("lint").linters["markdownlint-cli2"].parser
      opts.linters["markdownlint-cli2"] = {
        args = { "--config", config },
        parser = function(...)
          -- Project configuration can re-enable these rules.
          return vim.tbl_filter(function(diagnostic)
            return not vim.startswith(diagnostic.message, "error MD060/")
              and not vim.startswith(diagnostic.message, "error MD013/")
          end, parse(...))
        end,
      }
    end,
  },
  {
    "stevearc/conform.nvim",
    opts = {
      formatters = {
        ["markdownlint-cli2"] = {
          args = { "--config", config, "--fix", "$FILENAME" },
        },
      },
    },
  },
}
