U = require("util")

-- vim.lsp.set_log_level('debug') -- debug LSP

local servers = {
	basedpyright = {
		settings = {
			basedpyright = {
				typeCheckingMode = "basic",
			},
		},
	},
	bashls = {},
	clangd = {},
	cssls = {},
	elixirls = {},
	emmet_ls = {},
	gleam = {
		mason = false,
	},
	html = {},
	jsonls = {},
	julials = {},
	postgres_lsp = {},
	ruff = {},
	solargraph = {},
	sourcekit = {
		mason = false,
	},
	svelte = {},
	tailwindcss = {},
	taplo = {},
	zls = {},
}

vim.api.nvim_create_autocmd("LspAttach", {
	callback = function(args)
		local client = vim.lsp.get_client_by_id(args.data.client_id)
		local bufnr_attached = args.buf
		-- hover.nvim keymaps for all LSP buffers
		vim.keymap.set("n", "<Space>K", function()
			require("hover").open()
		end, { buffer = bufnr_attached, desc = "hover.nvim" })
		vim.keymap.set("n", "<Space>gK", function()
			require("hover").enter()
		end, { buffer = bufnr_attached, desc = "hover.nvim select" })
		-- Ruff organize imports
		if client and client.name == "ruff" then
			LazyVim.format.register({
				name = "ruff.organize_imports",
				priority = 50, -- Smaller than Conform's 100.
				primary = false, -- Conform is primary.
				format = function(bufnr)
					if bufnr == bufnr_attached then
						vim.lsp.buf.code_action({
							context = {
								only = { "source.organizeImports" },
								diagnostics = {},
							},
							apply = true,
						})
					end
				end,
				sources = function(_)
					return { "ruff.organize_imports" } -- Dummy name.
				end,
			})
		end
	end,
})

local function register_natural_syntax_ls()
	vim.lsp.config("natural_syntax_ls", {
		cmd = { U.fn.expand("~/.config/helper.sh/natural-syntax-ls.sh") },
		filetypes = { "tex", "markdown", "text" },
		single_file_support = true,
		init_options = {
			token_map_update = {
				CC = { type = "comment" },
				DT = { type = "comment" },
				IN = { type = "comment" },
				PDT = { type = "comment" },
				TO = { type = "comment" },
				UH = { type = "comment" },
				NN = vim.NIL,
				NNS = vim.NIL,
				VB = vim.NIL,
				VBD = vim.NIL,
				VBG = vim.NIL,
				VBN = vim.NIL,
				VBP = vim.NIL,
				VBZ = vim.NIL,
			},
		},
	})
end

local function register_assumls()
	vim.lsp.config("assumls", {
		cmd = { "assumls", "lsp" },
	})
	vim.lsp.enable("assumls", true)
end

local markdownlint_cli2_args = {
	"--config",
	U.expand("~/.config/.markdownlint-cli2.jsonc"),
}

return {
	{
		"stevearc/conform.nvim",
		opts = {
			formatters = {
				["bibtex-tidy"] = {
					prepend_args = {
						"--curly",
						"--numeric",
						"--months",
						"--tab",
						"--no-align",
						"--blank-lines",
						"--sort=special,year,month,key",
						"--drop-all-caps",
						"--no-escape",
						"--sort-fields",
						"--trailing-commas",
					},
				},
				fmtm = {
					command = "fmtm",
				},
				fmtt_latex = {
					command = "fmtt",
					args = { "-l" },
				},
				latexindent = {
					prepend_args = {
						"-l",
						U.expand("~/.config/latexindent_config.yaml"),
						"-m",
					},
				},
				markdownlint_cli2 = {
					prepend_args = markdownlint_cli2_args,
				},
				shfmt = {
					prepend_args = { "-i", "4", "-bn", "-ci", "-sr" },
				},
			},
			formatters_by_ft = {
				bib = { "bibtex-tidy" },
				css = { "prettierd" },
				markdown = { "fmtm" },
				python = { "ruff_format" },
				quarto = { "markdownlint-cli2", "fmtm" },
				javascript = { "prettierd" },
				sh = { "shfmt" },
				tex = { "fmtt_latex" },
				-- Prettierd
				handlebars = { "prettierd" },
				yaml = { "prettierd" },
			},
		},
	},

	{
		"neovim/nvim-lspconfig",
		lazy = false,
		opts = function(_, opts)
			register_natural_syntax_ls()
			register_assumls()
			vim.lsp.enable("sqruff", true)
			opts.diagnostics = U.deep_extend(opts.diagnostics, {
				virtual_text = {
					spacing = 1,
					source = false,
				},
			})
			opts.servers = U.deep_extend(opts.servers, servers)
			opts.setup = U.deep_extend(opts.setup, {
				rust_analyzer = function() -- Prevent double setup.
					return true
				end,
			})
		end,
	},

	{
		"mason-org/mason.nvim",
		opts = function(_, opts)
			-- Override and not to install with Mason.
			local to_remove = {
				stylua = true,
			}
			for index, program in ipairs(opts.ensure_installed) do
				if to_remove[program] then
					table.remove(opts.ensure_installed, index)
				end
			end
			-- Install these in addition.
			vim.list_extend(opts, {
				"bibtex-tidy",
				"prettierd",
			})
		end,
	},

	{
		"mfussenegger/nvim-lint",
		opts = function(_, _)
			local markdownlint_cli2 = require("lint").linters["markdownlint-cli2"]
			markdownlint_cli2.args = markdownlint_cli2_args
		end,
	},
}
