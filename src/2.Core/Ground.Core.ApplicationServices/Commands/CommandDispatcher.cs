using Ground.Core.Contracts.ApplicationServices.Commands;
using Ground.Core.RequestResponse.Commands;
using Ground.Utilities.Extensions;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using System.Diagnostics;

namespace Ground.Core.ApplicationServices.Commands
{
    /// <summary>
    /// Provides an implementation of the ICommandDispatcher interface, responsible for routing commands to their appropriate handlers.
    /// </summary>
    public class CommandDispatcher : ICommandDispatcher
    {
        #region Fields
        private readonly IServiceProvider _serviceProvider;
        private readonly ILogger<CommandDispatcher> _logger;
        private readonly Stopwatch _stopwatch;
        #endregion

        #region Constructors
        public CommandDispatcher(IServiceProvider serviceProvider, ILogger<CommandDispatcher> logger)
        {
            _serviceProvider = serviceProvider;
            _stopwatch = new Stopwatch();
            _logger = logger;
        }
        #endregion

        #region Send Commands
        /// <summary>
        /// Routes a command to its registered handler and returns the handler's result. Logs the routing and the
        /// processing time.
        /// </summary>
        /// <typeparam name="TCommand">The type of the command to send.</typeparam>
        /// <param name="command">The command to route to its handler.</param>
        /// <returns>A task that represents the asynchronous operation. The task result contains the <see cref="CommandResult"/>
        /// produced by the handler.</returns>
        public async Task<CommandResult> Send<TCommand>(TCommand command) where TCommand : class, ICommand
        {
            _stopwatch.Start();
            try
            {
                _logger.LogDebug("Routing command of type {CommandType} With value {Command}  Start at {StartDateTime}", command.GetType(), command, DateTime.Now);
                ICommandHandler<TCommand> handler;

                try
                {
                    handler = _serviceProvider.GetRequiredService<ICommandHandler<TCommand>>();
                }
                catch (InvalidOperationException ex)
                {
                    _logger.LogError(ex, "There is not suitable handler for {CommandType} Routing failed at {StartDateTime}.", command.GetType(), DateTime.Now);
                    throw;
                }

                return await handler.Handle(command);
            }            
            finally
            {
                _stopwatch.Stop();
                _logger.LogInformation(GroundEventId.PerformanceMeasurement, "Processing the {CommandType} command tooks {Millisecconds} Millisecconds", command.GetType(), _stopwatch.ElapsedMilliseconds);
            }

        }

        /// <summary>
        /// Routes a command to its registered handler and returns the handler's result. Logs the routing and the
        /// processing time.
        /// </summary>
        /// <typeparam name="TCommand">The type of the command to send.</typeparam>
        /// <typeparam name="TData">The type of the data returned in the command result.</typeparam>
        /// <param name="command">The command to route to its handler.</param>
        /// <returns>A task that represents the asynchronous operation. The task result contains the <see
        /// cref="CommandResult{TData}"/> produced by the handler.</returns>
        public async Task<CommandResult<TData>> Send<TCommand, TData>(TCommand command) where TCommand : class, ICommand<TData>
        {
            _stopwatch.Start();
            try
            {
                _logger.LogDebug("Routing command of type {CommandType} With value {Command}  Start at {StartDateTime}", command.GetType(), command, DateTime.Now);
                ICommandHandler<TCommand, TData> handler;

                try
                {
                    handler = _serviceProvider.GetRequiredService<ICommandHandler<TCommand, TData>>();
                }
                catch (InvalidOperationException ex)
                {
                    _logger.LogError(ex, "There is not suitable handler for {CommandType} Routing failed at {StartDateTime}.", command.GetType(), DateTime.Now);
                    throw;
                }

                return await handler.Handle(command);
            }
            finally
            {
                _stopwatch.Stop();
                _logger.LogInformation("Processing the {CommandType} command tooks {Millisecconds} Millisecconds", command.GetType(), _stopwatch.ElapsedMilliseconds);
            }
        }

        #endregion
    }
}
