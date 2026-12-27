# Realistic TMLE test for the Ymir sandbox. Offline. Writes only to the cwd.
# Usage: Rscript scenario.R <tier>   tier = smoke | real | heavy
suppressMessages({library(tmle); library(SuperLearner)})
tier <- commandArgs(TRUE)[1]; if (is.na(tier)) tier <- "real"
n <- c(smoke = 1000, real = 5000, heavy = 20000)[[tier]]
set.seed(20261227)
# Cohort-style data: 10 covariates, confounded binary exposure, binary outcome.
W <- data.frame(age = rnorm(n, 45, 12), female = rbinom(n, 1, .5),
                income = rlnorm(n, 10, .6), region = sample(1:5, n, TRUE),
                hh = rpois(n, 2) + 1, w6 = rnorm(n), w7 = rnorm(n),
                w8 = rbinom(n, 1, .3), w9 = runif(n), w10 = rnorm(n))
W$region <- factor(W$region); Wm <- model.matrix(~ ., W)[, -1]
ps <- plogis(-0.5 + 0.02 * (W$age - 45) + 0.4 * W$female - 0.3 * scale(log(W$income)) + 0.5 * W$w6 * W$w8)
A <- rbinom(n, 1, ps)
Y <- rbinom(n, 1, plogis(-1 + 0.5 * A + 0.03 * (W$age - 45) + 0.3 * W$w7^2 - 0.4 * W$w8))
true_rd <- mean(plogis(-1 + 0.5 + 0.03 * (W$age - 45) + 0.3 * W$w7^2 - 0.4 * W$w8)) -
           mean(plogis(-1 + 0.03 * (W$age - 45) + 0.3 * W$w7^2 - 0.4 * W$w8))
lib <- if (tier == "smoke") c("SL.glm", "SL.mean") else NULL   # NULL = tmle defaults (dbarts, glmnet, gam)
t0 <- proc.time()[["elapsed"]]
fit <- if (is.null(lib)) tmle(Y, A, as.data.frame(Wm), family = "binomial") else
       tmle(Y, A, as.data.frame(Wm), family = "binomial", Q.SL.library = lib, g.SL.library = lib)
sec <- proc.time()[["elapsed"]] - t0
est <- fit$estimates$ATE
out <- sprintf('{"tier":"%s","n":%d,"ate":%.4f,"lo":%.4f,"hi":%.4f,"true":%.4f,"covered":%s,"close":%s,"seconds":%.1f}',
               tier, n, est$psi, est$CI[1], est$CI[2], true_rd,
               tolower(est$CI[1] <= true_rd && true_rd <= est$CI[2]), tolower(abs(est$psi - true_rd) < 0.05), sec)
writeLines(out, "tmle-result.json"); cat(out, "\n")
